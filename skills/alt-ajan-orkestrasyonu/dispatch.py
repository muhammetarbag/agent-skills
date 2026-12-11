#!/usr/bin/env python3
"""Alt ajan dağıtım betiği.

Orkestratör (hangi model olursa olsun) işçi modelleri bununla çağırır:
katalogdan modeli bulur, kotayı ve iş bütçesini denetler, boş bir scratch klasöründe
(bash/yazma izni varsa bwrap sandbox'ında) çalıştırır, cevabı ve ölçümleri dosyaya
yazar, kayıt defterine ekler.

Kullanım:
  dispatch.py quota [--yenile]
  dispatch.py run --model deepseek --kosu IS_ADI --gorev "..." [--gorev-dosya F]
                  [--hedef .. --neden .. --sinir .. --sinir .. --bitti ..]
                  [--etiket ad] [--dosyalar a b] [--korunan t.py] [--yaz] [--bash] [--sure 600]
                  [--yedek flash argon] [--min-kota 20] [--zorla] [--kuru] [--en-fazla 6000] [--tmux]
  dispatch.py par plan.json [--kosu IS_ADI] [--tmux]
  dispatch.py denetle RUN_KLASORU [--model flash] [--kosu IS_ADI] [--odak ".."] [--bash] [--tmux]
  dispatch.py ledger [--kosu IS_ADI] [--dakika N] [--son N]
  dispatch.py izle [--temizle]

Kota devri: --yedek (plan.json'da "yedek": [...]) sırayla denenir. Ana model kota eşiğinin altındaysa
veya çalışırken limit/429 hatası verirse sıradaki modele geçilir. Başarısız kalan işler
~/.cache/alt-ajan/backlog/ altına plan olarak yazılır; 'dispatch.py par <o dosya>' kaldığı yerden sürer.
Kısa brif: --hedef ve --bitti verilirse görev metni Hedef/Neden/Sınırlar/Bitti/Nerede şablonundan kurulur.
--korunan: işçiye salt okunur kopya verilir; işçi değiştirirse sonuç geçersiz sayılır (test kilidi).
denetle: işçinin görev+cevap+dosyalarını farklı aileden, sıfır bağlamlı bir denetçiye "çürüt" diye verir.

--tmux (veya ALT_AJAN_TMUX=1): her işçi ayrı tmux soketindeki 'isciler' oturumunda kendi
penceresinde canlı akışla çalışır. İzlemek için: dispatch.py izle
(= tmux -L isciler attach -t =isciler). Ctrl-c işçiyi durdurur; orkestratör hata olarak görür.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path.home()
CACHE = Path(os.environ.get("ALT_AJAN_DIR", HOME / ".cache" / "alt-ajan"))
QUOTA_FILE = CACHE / "quota.json"
LEDGER = CACHE / "ledger.jsonl"
RUNS = CACHE / "runs"
BACKLOG = CACHE / "backlog"
QUOTA_TTL = 300  # saniye
BUTCE_FILE = CACHE / "butceler.json"  # iş adı -> orkestratörün plan için bildirdiği çağrı bütçesi
MISTRAL_BUDGET_URL = "https://api.mistral.ai/v1/billing/budget"
AI_USAGEBAR_CONFIG = HOME / ".config" / "ai-usagebar" / "config.toml"
# Çalışırken kota/limit hatası. Yalnızca başarısız ya da çok kısa cevaplarda aranır.
LIMIT_RE = re.compile(r"rate.?limit|\b429\b|quota|usage limit|too many requests|resource.?exhausted|"
                      r"limit(?:i|ine)? (?:doldu|aşıldı)|hit your .{0,20}limit|"
                      r"ai credits?.*(?:exceeded|exhausted|limit)|plan:\s*100%\s*used", re.I)
IC_ANAHTARLAR = {"_onceden_denetlendi"}
EXIT_KOTA = 3
EXIT_YASAK = 4
EXIT_BUTCE = 5

# Sandbox: ev dizini gizlenir, yalnızca bunlar salt okunur görünür (işçinin motoru çalışsın diye).
SANDBOX_RO = [HOME / ".local" / "bin", HOME / ".local" / "share" / "uv", HOME / ".local" / "share" / "mise",
              HOME / ".config" / "gh", HOME / ".agents" / "skills", HOME / ".claude" / "skills",
              HOME / ".cache" / "beyin" / "context.md"]
# Motorun kendi durumunu yazması gereken yerler (sandbox içinde yazılabilir).
SANDBOX_RW = {
    "vibe": [HOME / ".vibe"],
    "agy": [HOME / ".gemini", HOME / ".config" / "antigravity"],
    "copilot": [HOME / ".copilot", HOME / ".cache" / "copilot"],
}

# Ayrı soket ve boş config: kullanıcının tmux oturumları ve tmux.conf ayarları (renumber-windows,
# automatic-rename) etkilenmez, etkilemez.
TMUX = ["tmux", "-L", "isciler", "-f", "/dev/null"]
TMUX_OTURUM = "isciler"
_tmux_kilit = threading.Lock()
_tmux_ipucu_verildi = False


def log(msg):
    print(msg, file=sys.stderr)


def katalog():
    return json.loads((HERE / "katalog.json").read_text())


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- kota

def parse_usage(text):
    rows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) >= 4 and parts[2].endswith("%"):
            try:
                rows.append({"havuz": parts[0], "olcu": parts[1],
                             "kalan": int(parts[2].rstrip("%")), "sifirlanma": parts[3]})
            except ValueError:
                continue
    return rows


def mistral_key():
    key = os.environ.get("MISTRAL_API_KEY", "")
    if key:
        return key
    try:
        import tomllib
        with AI_USAGEBAR_CONFIG.open("rb") as f:
            for entry in tomllib.load(f).get("custom", []):
                if entry.get("id") == "mistral":
                    return entry.get("api_key", "")
    except (OSError, ValueError):
        pass
    return ""


def fetch_mistral():
    """Mistral faturalama bütçesi: vibe (DeepSeek/Mistral modelleri, havuz 'mistral') ve API.
    Anahtar MISTRAL_API_KEY ya da ai-usagebar config'indeki 'mistral' girdisi."""
    key = mistral_key()
    if not key:
        return [], "Mistral anahtarı yok (MISTRAL_API_KEY veya ai-usagebar config)"
    import urllib.request
    req = urllib.request.Request(MISTRAL_BUDGET_URL, headers={"Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.load(r)
    except (OSError, ValueError) as e:
        return [], f"Mistral bütçesi okunamadı: {e}"
    rows = []
    for alan, havuz, olcu in (("vibe_budget", "mistral", "Vibe Monthly Budget"),
                              ("api_budget", "mistral-api", "API Monthly Budget")):
        b = data.get(alan)
        try:
            kalan = max(0, min(100, int(100 - float(b["usage_percentage"]))))
        except (TypeError, KeyError, ValueError):
            continue
        rows.append({"havuz": havuz, "olcu": olcu, "kalan": kalan, "sifirlanma": str(b.get("reset_at", ""))})
    return rows, None if rows else "Mistral bütçe cevabı ayrıştırılamadı"


CLAUDE_CODE_USAGE = HOME / ".local/state/omarchy/agents/usage/claude.json"
COPILOT_USAGE = HOME / ".local/state/omarchy/agents/usage/copilot.json"


def _fetch_omarchy_usage(path, havuz, ad):
    """Omarchy agents panelinin kullanım kaydından (~15 dk'da bir güncellenir) kalan % okur."""
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return [], f"{ad} limitleri okunamadı (Omarchy agents kaydı yok)"
    rows = []
    for lim in d.get("limits") or []:
        try:
            kalan = max(0, min(100, round((1 - float(lim["percent"])) * 100)))
        except (KeyError, TypeError, ValueError):
            continue
        rows.append({"havuz": havuz, "olcu": str(lim.get("label", "")), "kalan": kalan,
                     "sifirlanma": str(lim.get("resetsAt", ""))})
    yas_dk = (time.time() * 1000 - float(d.get("limitsFetchedAt") or 0)) / 60000
    hata = None
    if not rows:
        hata = f"{ad} limitleri kayıtta yok"
    elif d.get("limitsStale") or yas_dk > 30:
        hata = f"{ad} limitleri {int(yas_dk)} dk önce okundu, güncel olmayabilir"
    return rows, hata


def fetch_claude_code():
    """Claude Code aboneliğinin (T3'te claudeAgent işçileri; kullanıcının kendi oturumuyla ortak)
    5 saatlik ve haftalık limitleri."""
    return _fetch_omarchy_usage(CLAUDE_CODE_USAGE, "claude-code", "Claude Code")


def fetch_copilot():
    """GitHub Copilot Pro (Student) aylık AI kredi kotası."""
    return _fetch_omarchy_usage(COPILOT_USAGE, "copilot", "Copilot")


def fetch_quota(yenile=False):
    """agy /usage çıktısını, Mistral bütçesini, Claude Code ve Copilot limitlerini okur, 5 dk önbellekler.
    Okunamazsa rows boş döner."""
    if not yenile and QUOTA_FILE.exists() and time.time() - QUOTA_FILE.stat().st_mtime < QUOTA_TTL:
        try:
            return json.loads(QUOTA_FILE.read_text())
        except json.JSONDecodeError:
            pass
    rows, hata = [], None
    try:
        p = subprocess.run(["agy", "-p", "/usage"], capture_output=True, text=True, timeout=90)
        rows = parse_usage(p.stdout)
        if not rows:
            hata = "agy /usage çıktısı ayrıştırılamadı"
    except (OSError, subprocess.TimeoutExpired) as e:
        hata = f"agy /usage çalışmadı: {e}"
    for ek_rows, ek_hata in (fetch_mistral(), fetch_claude_code(), fetch_copilot()):
        rows += ek_rows
        if ek_hata:
            hata = f"{hata}; {ek_hata}" if hata else ek_hata
    data = {"okundu": now_iso(), "rows": rows, "hata": hata}
    if rows:
        CACHE.mkdir(parents=True, exist_ok=True)
        QUOTA_FILE.write_text(json.dumps(data, ensure_ascii=False))
    return data


def pool_min(quota, havuz):
    vals = [r["kalan"] for r in quota["rows"] if r["havuz"] == havuz]
    return min(vals) if vals else None


def local_time(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%d %b %H:%M")
    except ValueError:
        return iso


def kalan_sure(iso):
    """Sıfırlanmaya kalan süre: '2g 5s', '3s 20dk', '45dk'; okunamazsa ''."""
    try:
        sn = (datetime.fromisoformat(iso.replace("Z", "+00:00")) - datetime.now(timezone.utc)).total_seconds()
    except (ValueError, TypeError):
        return ""
    if sn <= 0:
        return "sıfırlandı"
    g, s, dk = int(sn // 86400), int(sn % 86400 // 3600), int(sn % 3600 // 60)
    return f"{g}g {s}s" if g else (f"{s}s {dk}dk" if s else f"{dk}dk")


def kosu_butce(kosu, cat, yeni=None):
    """İşin çağrı bütçesi: orkestratör planda belirler, ilk çağrıda --butce ile bildirir ve
    sonraki çağrılar onu kullanır. Bildirilmemişse katalogdaki varsayılan."""
    kayit = {}
    if BUTCE_FILE.exists():
        try:
            kayit = json.loads(BUTCE_FILE.read_text())
        except json.JSONDecodeError:
            kayit = {}
    if kosu and yeni:
        kayit[kosu] = int(yeni)
        CACHE.mkdir(parents=True, exist_ok=True)
        BUTCE_FILE.write_text(json.dumps(kayit, ensure_ascii=False, indent=1))
    return kayit.get(kosu) if kosu in kayit else cat["esikler"].get("is_basina_cagri")


def read_ledger():
    if not LEDGER.exists():
        return []
    out = []
    for line in LEDGER.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def kosu_cagri_sayisi(kosu):
    return sum(1 for e in read_ledger() if e.get("kosu") == kosu)


def cmd_quota(args):
    q = fetch_quota(args.yenile)
    print(f"Kota (okundu {q['okundu']}):")
    if q["hata"]:
        print(f"  UYARI: {q['hata']}")
    for r in q["rows"]:
        print(f"  {r['havuz']:<24} {r['olcu']:<32} kalan %{r['kalan']:<4} sıfırlanma {local_time(r['sifirlanma'])}"
              f"  ({kalan_sure(r['sifirlanma'])} kaldı)")
    since = time.time() - 86400
    mine = {}
    for e in read_ledger():
        if e.get("ts_epoch", 0) >= since:
            m = mine.setdefault(e["model"], {"cagri": 0, "usd": 0.0})
            m["cagri"] += 1
            m["usd"] += e.get("maliyet_usd") or 0.0
    if mine:
        print("Son 24 saatte kendi çağrılarımız:")
        for k, v in sorted(mine.items()):
            print(f"  {k:<12} {v['cagri']} çağrı  ${v['usd']:.4f}")
    return 0


# ---------------------------------------------------------------- çalıştırma

def _worker_path():
    """~/.local/bin'i PATH'e ekler (copilot, gh auth keyring'i buradan bulur)."""
    cur = os.environ.get("PATH", "")
    local_bin = str(HOME / ".local" / "bin")
    parts = cur.split(os.pathsep) if cur else []
    if local_bin not in parts:
        parts.insert(0, local_bin)
    return os.pathsep.join(parts)


def _copilot_disabled_mcps():
    """İşçi çağrısında kullanıcı MCP'lerini kapatır (başlatma süresi ve token yükü olmasın)."""
    try:
        cfg = json.loads((HOME / ".copilot" / "mcp-config.json").read_text())
        names = list((cfg.get("mcpServers") or {}).keys())
    except (OSError, ValueError, AttributeError):
        return []
    out = []
    for n in names:
        out += ["--disable-mcp-server", str(n)]
    return out


def build_cmd(model, prompt, yaz, bash, export_dir, akis=False):
    if model["motor"] == "agy":
        # --mode plan kullanma: agy -p içinde plan modunda yalnızca implementation_plan.md yazıp
        # onay bekleyerek çıkar, arama/araç çalıştırmaz. Salt okunur koruma bwrap (--ro-bind) ile sağlanır.
        cmd = ["agy", "--model", model["kimlik"], "--mode", "auto", "--dangerously-skip-permissions"]
        if akis:
            cmd += ["--output-format", "stream-json"]
        return cmd + ["-p", prompt]
    if model["motor"] == "copilot":
        cmd = ["copilot", "--model", model["kimlik"],
               "--output-format", "json",
               "--usage-output-file", str(export_dir / "usage.json"),
               "--disable-builtin-mcps", "--no-custom-instructions",
               "--no-ask-user", "--no-auto-update"]
        cmd += _copilot_disabled_mcps()
        if model.get("efor"):
            cmd += ["--reasoning-effort", model["efor"]]
        if bash:
            cmd += ["--allow-all-tools"]
        elif yaz:
            cmd += ["--allow-tool", "write", "--allow-tool", "read", "--deny-tool", "shell"]
        else:
            cmd += ["--deny-tool", "shell", "--deny-tool", "write", "--allow-tool", "read"]
        return cmd + ["-p", prompt]
    cmd = ["vibe", "--model", model["kimlik"], "--output", "streaming" if akis else "json",
           "--output-dir", str(export_dir)]
    if not bash:
        cmd += ["--disabled-tools", "bash"]
    return cmd + ["-p", prompt]


def sandbox_prefix(model, run_dir, work, ro_work=False):
    """bwrap önekini döndürür; bwrap yoksa None. Ev dizini gizlenir, işçi yalnızca kendi
    klasöründe (ve motorunun durum dizininde) yazabilir. ro_work=True ise run_dir de salt okunur
    bağlanır (agy salt okunur işçiler için). Ağ açık kalır (API için gerekli)."""
    if not shutil.which("bwrap"):
        return None
    cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
           "--tmpfs", str(HOME), "--unshare-pid", "--die-with-parent"]
    for p in SANDBOX_RO:
        if p.exists():
            cmd += ["--ro-bind", str(p), str(p)]
    for p in SANDBOX_RW[model["motor"]]:
        if p.exists():
            cmd += ["--bind", str(p), str(p)]
    bind_flag = "--ro-bind" if ro_work else "--bind"
    cmd += [bind_flag, str(run_dir), str(run_dir), "--chdir", str(work)]
    return cmd


def ndjson(text):
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def parse_vibe(stdout, export_dir):
    """--output json (tek dizi) veya --output streaming (satır başına bir kayıt); kayıtlar aynı."""
    answer, tools = None, []
    try:
        try:
            j = json.loads(stdout)
        except json.JSONDecodeError:
            j = ndjson(stdout)
        for e in j:
            if e.get("type") == "effect" and e.get("title"):
                tools.append(str(e["title"])[:80])
        msgs = [e for e in j if e.get("type") == "message" and e.get("role") == "assistant"]
        if msgs:
            answer = "".join(x.get("text", "") for x in msgs[-1].get("content", []) if x.get("type") == "text")
    except (json.JSONDecodeError, TypeError, AttributeError):
        pass
    usage, cost = {}, None
    try:
        ex = json.loads((export_dir / "export.json").read_text())
        usage, cost = ex.get("usage") or {}, ex.get("cost_usd")
    except (OSError, json.JSONDecodeError):
        pass
    return answer, tools, usage, cost


def parse_agy_akis(stdout):
    """agy --output-format stream-json: cevap ve token sayısı son 'result' satırında."""
    olaylar = ndjson(stdout)
    tools = [str(e["step_update"].get("tool_name"))[:80] for e in olaylar
             if e.get("event") == "step_update" and e["step_update"].get("step_type") == "tool"
             and e["step_update"].get("state") == "DONE"]
    sonuc = next((e["result"] for e in reversed(olaylar) if e.get("event") == "result"), None)
    if sonuc is None:
        parca = "".join(e["step_update"].get("text_delta", "") for e in olaylar
                        if e.get("event") == "step_update")
        return (parca or None), tools, {}
    return sonuc.get("response"), tools, sonuc.get("usage") or {}


def parse_copilot(stdout, export_dir):
    """copilot --output-format json (JSONL) + --usage-output-file usage.json ayrıştırıcısı."""
    olaylar = ndjson(stdout)
    answer, tools, errs, calisan = None, [], [], None
    deltas = []
    for e in olaylar:
        t = e.get("type")
        d = e.get("data") or {}
        if t == "session.auto_mode_resolved" and d.get("chosenModel"):
            calisan = str(d["chosenModel"])
        elif t == "tool.execution_start" and d.get("toolName"):
            tools.append(str(d["toolName"])[:80])
        elif t == "assistant.message_delta" and d.get("deltaContent"):
            deltas.append(str(d["deltaContent"]))
        elif t == "assistant.message":
            if d.get("model"):
                calisan = str(d["model"])
            if d.get("content"):
                answer = str(d["content"])
        elif t == "session.error" and d.get("message"):
            errs.append(str(d["message"]))
    if answer is None and deltas:
        answer = "".join(deltas)
    usage, ai_kredi = {}, None
    try:
        u = json.loads((export_dir / "usage.json").read_text())
        if u.get("currentModel"):
            calisan = str(u["currentModel"])
        if isinstance(u.get("totalNanoAiu"), (int, float)):
            ai_kredi = round(u["totalNanoAiu"] / 1e9, 4)
        in_tok = sum((m.get("usage") or {}).get("inputTokens") or 0
                     for m in (u.get("modelMetrics") or {}).values())
        out_tok = sum((m.get("usage") or {}).get("outputTokens") or 0
                      for m in (u.get("modelMetrics") or {}).values())
        if in_tok or out_tok:
            usage = {"input_tokens": in_tok, "output_tokens": out_tok}
    except (OSError, json.JSONDecodeError, TypeError, AttributeError):
        pass
    return answer, tools, usage, ai_kredi, calisan, ("\n".join(errs) if errs else None)


# ---------------------------------------------------------------- tmux modu

def tmux(*args, check=True):
    return subprocess.run(TMUX + list(args), capture_output=True, text=True, check=check)


def tmux_hazirla():
    """Oturumu oluşturur. Paralel başlatmada new-session yarışır; hatayı yutup varlığı doğrularız."""
    global _tmux_ipucu_verildi
    with _tmux_kilit:
        tmux("new-session", "-d", "-s", TMUX_OTURUM, "-n", "panel", "-x", "200", "-y", "50",
             "sleep", "infinity", check=False)
        tmux("has-session", "-t", f"={TMUX_OTURUM}")
        # Kendi soketimizde global: biten pencereler inceleme için açık kalır.
        tmux("set-option", "-g", "-w", "remain-on-exit", "on")
        if not _tmux_ipucu_verildi:
            log(f"İşçiler tmux'ta. İzlemek için: python3 {Path(__file__).resolve()} izle")
            _tmux_ipucu_verildi = True


def alt_surecler(kok):
    """kok ve bütün torunlarının PID'leri. vibe, modeli (vibe-rs) ayrı süreç grubunda başlattığı için
    killpg yetmez; ağacı /proc'tan toplarız."""
    cocuk = {}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                ppid = int((d / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            cocuk.setdefault(ppid, []).append(int(d.name))
    out, yigin = [], [kok]
    while yigin:
        p = yigin.pop()
        out.append(p)
        yigin.extend(cocuk.get(p, []))
    return out


def durdur(pane_pid):
    """Pencerenin süreç ağacını (boru hattı, bwrap, model süreci) önce TERM, 5 sn sonra KILL ile durdurur."""
    pidler = alt_surecler(pane_pid)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for p in pidler:
            try:
                os.kill(p, sig)
            except (ProcessLookupError, PermissionError):
                pass
        for _ in range(10):
            pidler = [p for p in pidler if Path(f"/proc/{p}").exists()]
            if not pidler:
                return
            time.sleep(0.5)


def tmux_calistir(cmd, work, run_dir, tag, motor, sure):
    """İşçiyi tmux penceresinde çalıştırır; (stdout, stderr, çıkış kodu, pencere) döndürür."""
    tmux_hazirla()
    akis, cikis, err = run_dir / "akis.ndjson", run_dir / "cikis", run_dir / "stderr.txt"
    goster = shlex.join([sys.executable, "-I", str(Path(__file__).resolve()), "goster", motor])
    q = lambda p: shlex.quote(str(p))
    runner = run_dir / "runner.sh"
    runner.write_text(
        "#!/bin/bash\n"
        f"cd {q(work)}\n"
        f"export PATH={q(_worker_path())} ALT_AJAN_DEPTH=1\n"
        f"{shlex.join(cmd)} 2>{q(err)} </dev/null | tee {q(akis)} | {goster}\n"
        "rc=${PIPESTATUS[0]}\n"
        f"echo \"$rc\" > {q(cikis)}.tmp && mv {q(cikis)}.tmp {q(cikis)}\n"
        "printf '\\n=== bitti: çıkış %s ===\\n' \"$rc\"\n"
        "exit \"$rc\"\n")
    pencere = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", f"={TMUX_OTURUM}:",
                   "-n", tag, "-c", str(work), "bash", str(runner)).stdout.strip()
    t0, kod, not_ = time.time(), None, ""
    while kod is None:
        if cikis.exists():
            kod = int(cikis.read_text().strip() or 1)
            break
        # Canlı pencerede status/signal boş gelir; boşlukla bölmek alanları kaydırır.
        p = tmux("list-panes", "-t", pencere, "-F",
                 "#{pane_dead}|#{pane_dead_status}|#{pane_dead_signal}|#{pane_pid}", check=False)
        if p.returncode != 0:
            kod, not_ = 130, "tmux penceresi dışarıdan kapatıldı"
            break
        dead, status, sig, pid = (p.stdout.strip().split("|") + ["", "", "", ""])[:4]
        if dead == "1":
            if cikis.exists():
                continue
            # Runner 'cikis' yazamadan öldü: Ctrl-c veya dışarıdan sinyal.
            kod = 128 + int(sig) if sig else int(status or 1)
            not_ = f"işçi sinyalle durduruldu (sinyal {sig})" if sig else "işçi cikis yazmadan bitti"
            break
        if time.time() - t0 > sure:
            durdur(int(pid))
            kod, not_ = 124, "zaman aşımı"
            break
        time.sleep(0.5)
    stdout = akis.read_text(errors="replace") if akis.exists() else ""
    stderr = err.read_text(errors="replace") if err.exists() else ""
    if not_:
        stderr = (stderr + "\n" + not_).strip()
    return stdout, stderr, kod, pencere


def tek_satir(s, n=160):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def goster_satir(e, motor):
    """Akıştaki bir olayı izleyen insan için tek satıra çevirir; gösterilmeyecekse None."""
    if motor == "vibe":
        t = e.get("type")
        metin = "".join(x.get("text", "") for x in e.get("content", []) if x.get("type") == "text")
        if t == "message" and e.get("role") == "user":
            return "görev: " + tek_satir(metin)
        if t == "reasoning":
            return "düşünce: " + tek_satir(e.get("text") or e.get("summary") or "")
        if t == "effect":
            girdi = (e.get("detail") or {}).get("input")
            if isinstance(girdi, dict):
                girdi = girdi.get("command") or json.dumps(girdi, ensure_ascii=False)
            st = e.get("state") or {}
            return (f"araç {e.get('title')}: {tek_satir(girdi or '', 100)} -> {st.get('status')}"
                    + (f" | {tek_satir(st.get('outputText'), 80)}" if st.get("outputText") else ""))
        if t == "message" and e.get("role") == "assistant":
            return "cevap:\n" + metin
        return None
    if motor == "copilot":
        t = e.get("type")
        d = e.get("data") or {}
        if t == "session.auto_mode_resolved":
            return f"seçilen model: {d.get('chosenModel')}"
        if t == "tool.execution_start":
            return f"araç {d.get('toolName')}: {tek_satir(json.dumps(d.get('arguments'), ensure_ascii=False), 100)}"
        if t == "tool.execution_complete":
            out = (d.get("result") or {}).get("content") or ""
            return f"araç bitti: {'ok' if d.get('success') else 'HATA'}" + (f" | {tek_satir(out, 80)}" if out else "")
        if t == "assistant.message" and d.get("content"):
            return "cevap:\n" + str(d["content"])
        if t == "session.error":
            return f"HATA: {d.get('message')}"
        if t == "result":
            u = e.get("usage") or {}
            return f"sonuç: çıkış {e.get('exitCode')}, {round(float(u.get('sessionDurationMs') or 0) / 1000, 1)} sn"
        return None
    ev = e.get("event")
    if ev == "init":
        return f"başladı: model {(e.get('init') or {}).get('model')}"
    if ev == "result":
        r = e.get("result") or {}
        return (f"sonuç: {r.get('status')}, {round(float(r.get('duration_seconds') or 0), 1)} sn, "
                f"{(r.get('usage') or {}).get('total_tokens')} token")
    su = e.get("step_update") or {}
    if su.get("step_type") == "tool" and su.get("state") == "DONE":
        info = su.get("tool_info") or {}
        return (f"araç {su.get('tool_name')}: {tek_satir(json.dumps(info.get('parameters'), ensure_ascii=False), 100)}"
                f" -> {tek_satir(info.get('output') or '', 80)}")
    if su.get("text_delta", "").strip():
        return "metin: " + su["text_delta"].rstrip()
    return None


def cmd_goster(a):
    try:
        for line in sys.stdin:
            line = line.rstrip("\n")
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                print(line, flush=True)
                continue
            s = goster_satir(e, a.motor) if isinstance(e, dict) else None
            if s:
                print(f"{datetime.now():%H:%M:%S} {s}", flush=True)
    except KeyboardInterrupt:
        return 130
    return 0


def cmd_izle(a):
    if not shutil.which("tmux"):
        print("tmux kurulu değil.", file=sys.stderr)
        return 1
    if tmux("has-session", "-t", f"={TMUX_OTURUM}", check=False).returncode != 0:
        print("İşçi oturumu yok (henüz --tmux ile işçi çalışmadı).", file=sys.stderr)
        return 1
    if a.temizle:
        p = tmux("list-panes", "-s", "-t", f"={TMUX_OTURUM}", "-F", "#{pane_dead} #{window_id}")
        olu = [w for d, w in (x.split() for x in p.stdout.splitlines()) if d == "1"]
        for w in olu:
            tmux("kill-window", "-t", w, check=False)
        print(f"{len(olu)} biten pencere kapatıldı.")
        return 0
    os.execvp("tmux", TMUX + ["attach", "-t", f"={TMUX_OTURUM}"])


def brif_kur(spec):
    """Hedef/Neden/Sınırlar/Bitti alanlarından görev metni kurar. Brif yoksa None, eksikse ValueError."""
    alanlar = ("hedef", "neden", "sinirlar", "bitti")
    if not any(spec.get(k) for k in alanlar):
        return None
    eksik = [k for k in ("hedef", "bitti") if not spec.get(k)]
    if eksik:
        raise ValueError(f"brif eksik: {', '.join(eksik)} zorunlu (hedef ve bitti olmadan iş bitmez)")
    satir = [f"Hedef: {spec['hedef']}"]
    if spec.get("neden"):
        satir.append(f"Neden: {spec['neden']}")
    if spec.get("sinirlar"):
        satir.append("Sınırlar:\n" + "\n".join(f"- {s}" for s in spec["sinirlar"]))
    satir.append(f"Bitti sayılır: {spec['bitti']}")
    adlar = [Path(f).name for f in (spec.get("dosyalar") or []) + (spec.get("korunan") or [])]
    if adlar:
        satir.append("Nerede: girdi dosyaları çalışma klasöründe: " + ", ".join(adlar))
    if spec.get("korunan"):
        satir.append("Salt okunur (değiştirme, yalnızca kullan): "
                     + ", ".join(Path(f).name for f in spec["korunan"]))
    ek = spec.get("gorev") or (Path(spec["gorev_dosya"]).read_text() if spec.get("gorev_dosya") else "")
    if ek.strip():
        satir.append("Ayrıntı:\n" + ek.strip())
    return "\n".join(satir)


def sha256(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def run_one(spec, kuru=False):
    cat = katalog()
    name = spec["model"]
    model = cat["modeller"].get(name)
    tag = spec.get("etiket") or name
    kosu = spec.get("kosu")
    res = {"etiket": tag, "model": name, "ok": False}
    if model is None:
        res["hata"] = f"katalogda yok: {name}. Seçenekler: {', '.join(cat['modeller'])}"
        res["cikis"] = EXIT_YASAK
        return res
    if not model.get("kullan", True) and not spec.get("zorla"):
        res["hata"] = f"{name} kapalı: {model.get('neden_kapali', 'katalogda kullan=false')}. Zorlamak için --zorla."
        res["cikis"] = EXIT_YASAK
        return res

    yaz = bool(spec.get("yaz")) or bool(model.get("yaz"))
    bash = bool(spec.get("bash"))
    limit = kosu_butce(kosu, cat, spec.get("butce"))
    if kosu and limit and not spec.get("zorla") and not spec.get("_onceden_denetlendi"):
        n = kosu_cagri_sayisi(kosu)
        if n + 1 > limit:
            res["hata"] = (f"iş bütçesi doldu: '{kosu}' işinde {n} çağrı yapıldı, üst sınır {limit}. "
                           "Plan büyüdüyse --butce ile yeni bütçeyi bildir (kullanıcı onayıyla) ya da --zorla.")
            res["cikis"] = EXIT_BUTCE
            return res

    min_kota = spec.get("min_kota", cat["esikler"]["min_kota_yuzde"])
    kota_once = None
    if model.get("havuz"):
        q = fetch_quota()
        kota_once = pool_min(q, model["havuz"])
        if kota_once is None:
            log(f"UYARI: {model['havuz']} havuzunun kotası okunamadı ({q.get('hata')}); devam ediliyor.")
        elif kota_once < min_kota and not spec.get("zorla"):
            res["hata"] = (f"kota düşük: {model['havuz']} kalan %{kota_once} < eşik %{min_kota}. "
                           "Başka havuzdan model seç, bekle ya da --zorla.")
            res["cikis"] = EXIT_KOTA
            return res

    try:
        prompt = brif_kur(spec)
    except ValueError as e:
        res["hata"] = str(e)
        res["cikis"] = EXIT_YASAK
        return res
    if prompt is None:
        prompt = spec.get("gorev") or ""
        if spec.get("gorev_dosya"):
            prompt = Path(spec["gorev_dosya"]).read_text()
    if not prompt.strip():
        res["hata"] = "görev boş"
        res["cikis"] = EXIT_YASAK
        return res

    tmux_mod = bool(spec.get("tmux") or os.environ.get("ALT_AJAN_TMUX"))
    if tmux_mod and not shutil.which("tmux"):
        log("UYARI: tmux kurulu değil; işçi görünmez modda çalışacak.")
        tmux_mod = False

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = RUNS / f"{stamp}-{tag}"
    work = run_dir / "is"
    export = run_dir / "export"
    cmd = build_cmd(model, prompt, yaz, bash, export, akis=tmux_mod)
    sandbox = None
    if (model["motor"] == "vibe" and bash) or (model["motor"] == "agy") or (model["motor"] == "copilot" and (yaz or bash)):
        ro_work = (model["motor"] == "agy" and not yaz)
        sandbox = sandbox_prefix(model, run_dir, work, ro_work=ro_work)
        if sandbox is None and not spec.get("zorla"):
            res["hata"] = "agy ve bash/yazma işçileri için bwrap gerekli ama bulunamadı. Zorlamak için --zorla (sandbox'sız)."
            res["cikis"] = EXIT_YASAK
            return res
    res["klasor"] = str(run_dir)
    if kuru:
        full = (sandbox or []) + cmd
        res.update(ok=True, kuru=True, sandbox=bool(sandbox), tmux=tmux_mod,
                   komut=[c if len(c) < 80 else c[:77] + "..." for c in full])
        return res
    work.mkdir(parents=True, exist_ok=True)
    export.mkdir(parents=True, exist_ok=True)
    girdi = set()
    for f in spec.get("dosyalar") or []:
        shutil.copy2(f, work / Path(f).name)
        girdi.add(Path(f).name)
    korunan = {}
    for f in spec.get("korunan") or []:
        hedef = work / Path(f).name
        shutil.copy2(f, hedef)
        hedef.chmod(0o444)
        korunan[hedef.name] = sha256(hedef)
        girdi.add(hedef.name)
    (run_dir / "gorev.txt").write_text(prompt)

    env = dict(os.environ, PATH=_worker_path(), ALT_AJAN_DEPTH="1")
    t0 = time.time()
    pencere = None
    if tmux_mod:
        stdout, stderr, code, pencere = tmux_calistir((sandbox or []) + cmd, work, run_dir, tag,
                                                      model["motor"], spec.get("sure", 600))
    else:
        try:
            p = subprocess.run((sandbox or []) + cmd, cwd=work, capture_output=True, text=True,
                               timeout=spec.get("sure", 600), env=env)
            stdout, stderr, code = p.stdout, p.stderr, p.returncode
        except subprocess.TimeoutExpired as e:
            stdout, stderr, code = (e.stdout or ""), "zaman aşımı", 124
            if isinstance(stdout, bytes):
                stdout = stdout.decode(errors="replace")
    sn = round(time.time() - t0, 1)

    tools, usage, cost, ai_kredi, calisan_model = [], {}, None, None, None
    if model["motor"] == "vibe":
        answer, tools, usage, cost = parse_vibe(stdout, export)
        if answer is None:
            answer = stdout
    elif model["motor"] == "copilot":
        answer, tools, usage, ai_kredi, calisan_model, copilot_err = parse_copilot(stdout, export)
        if copilot_err:
            stderr = (stderr + "\n" + copilot_err).strip()
        if answer is None:
            answer = "" if copilot_err else stdout
    elif tmux_mod:
        answer, tools, usage = parse_agy_akis(stdout)
        if answer is None:
            answer = stdout
    else:
        answer = stdout
    answer = (answer or "").strip()
    uretilen = sorted(str(f.relative_to(work)) for f in work.rglob("*")
                      if f.is_file() and f.name not in girdi)
    (run_dir / "cevap.txt").write_text(answer)
    (run_dir / "stderr.txt").write_text(stderr or "")
    ok = code == 0 and bool(answer)
    # Kısa cevapta da bakılır: bazı motorlar limit mesajını çıkış 0 ile cevap olarak döndürüyor.
    limit = (not ok or len(answer) < 400) and bool(LIMIT_RE.search(f"{stderr}\n{answer[:400]}"))
    if limit:
        ok = False
    degisen = [n for n, h in korunan.items() if not (work / n).exists() or sha256(work / n) != h]
    if degisen:
        ok = False
    meta = {"etiket": tag, "model": name, "motor": model["motor"], "kosu": kosu, "ok": ok,
            "cikis_kodu": code, "sn": sn, "cevap_karakter": len(answer), "kota_once": kota_once,
            "sandbox": bool(sandbox), "tmux_pencere": pencere, "limit_hatasi": limit,
            "korunan": sorted(korunan), "korunan_degisti": degisen,
            # Denenen araç çağrıları. Reddedilenler de listede; çalışanlarla karıştırma.
            "arac_kayitlari": tools[:15],
            "uretilen_dosyalar": [str(work / f) for f in uretilen][:30],
            "giris_token": usage.get("input_tokens"), "cikis_token": usage.get("output_tokens"),
            "maliyet_usd": cost, "ai_kredi": ai_kredi, "calisan_model": calisan_model}
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    CACHE.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a") as f:
        f.write(json.dumps(dict(meta, ts=now_iso(), ts_epoch=time.time()), ensure_ascii=False) + "\n")
    res.update(ok=ok, sn=sn, cevap=answer, cevap_dosya=str(run_dir / "cevap.txt"), meta=meta)
    if degisen:
        res["hata"] = f"korunan dosya değişti veya silindi: {', '.join(degisen)}. Sonuç geçersiz."
        res["cikis"] = 1
    elif limit:
        res["hata"] = f"limit/kota hatası (çıkış {code}): {tek_satir(stderr or answer, 300)}"
        res["cikis"] = EXIT_KOTA
        res["limit"] = True
    elif not ok:
        res["hata"] = f"çıkış kodu {code}; stderr: {(stderr or '').strip()[:300]}"
        res["cikis"] = 1
    return res


def run_yedekli(spec, kuru=False):
    """Ana modeli, kota reddi veya limit hatasında sırayla --yedek modellerini dener."""
    zincir = [spec["model"]] + [m for m in spec.get("yedek") or [] if m != spec["model"]]
    denenen, r = [], None
    for i, m in enumerate(zincir):
        s = dict(spec, model=m)
        if i and not s.get("etiket"):
            s["etiket"] = f"{spec.get('etiket') or spec['model']}-{m}"
        if denenen and denenen[-1]["cagrildi"]:
            # Önceki deneme modeli gerçekten çağırdı: yedek çağrı iş bütçesinden ayrıca düşer.
            s.pop("_onceden_denetlendi", None)
        r = run_one(s, kuru)
        denenen.append({"model": m, "ok": r["ok"], "hata": r.get("hata"), "cagrildi": "meta" in r})
        if r["ok"] or r.get("kuru"):
            break
        if r.get("cikis") != EXIT_KOTA:
            break
        if i + 1 < len(zincir):
            log(f"DEVİR: {m} kullanılamadı ({tek_satir(r.get('hata'), 160)}); {zincir[i + 1]} deneniyor.")
    r["denenen"] = denenen
    if len(denenen) > 1 and r["ok"]:
        r["devir"] = f"{denenen[0]['model']} -> {r['model']}"
    return r


def backlog_yaz(specs, kaynak=None, kosu=None):
    """Başarısız işleri par ile sürdürülebilir plan olarak yazar. Kaynak zaten backlog dosyasıysa
    üzerine yazar; hepsi bittiyse siler. Yazılan/silinen dosyanın yolunu döndürür."""
    temiz = [{k: v for k, v in s.items() if k not in IC_ANAHTARLAR and v is not None} for s in specs]
    if kaynak and Path(kaynak).resolve().parent == BACKLOG.resolve():
        hedef = Path(kaynak)
        if not temiz:
            hedef.unlink(missing_ok=True)
            return hedef
    elif not temiz:
        return None
    else:
        BACKLOG.mkdir(parents=True, exist_ok=True)
        hedef = BACKLOG / f"{kosu or 'kosusuz'}-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.json"
    hedef.write_text(json.dumps(temiz, ensure_ascii=False, indent=2))
    return hedef


def spec_from_args(a):
    return {"model": a.model, "gorev": a.gorev, "gorev_dosya": a.gorev_dosya, "etiket": a.etiket,
            "dosyalar": a.dosyalar, "korunan": a.korunan, "yaz": a.yaz, "bash": a.bash, "sure": a.sure,
            "min_kota": a.min_kota, "zorla": a.zorla, "kosu": a.kosu, "tmux": a.tmux or None,
            "yedek": a.yedek, "hedef": a.hedef, "neden": a.neden, "sinirlar": a.sinir, "bitti": a.bitti,
            "butce": a.butce}


def cmd_run(a):
    spec = {k: v for k, v in spec_from_args(a).items() if v is not None}
    for k in ("dosyalar", "korunan", "gorev_dosya"):
        if k in spec:
            spec[k] = ([str(Path(f).resolve()) for f in spec[k]] if isinstance(spec[k], list)
                       else str(Path(spec[k]).resolve()))
    r = run_yedekli(spec, a.kuru)
    if r.get("kuru"):
        print("KURU ÇALIŞMA:", json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    if not r["ok"]:
        print(f"HATA ({r['model']}): {r.get('hata')}", file=sys.stderr)
        if len(r["denenen"]) > 1:
            print("Denenen: " + ", ".join(d["model"] for d in r["denenen"]), file=sys.stderr)
        if r.get("cevap_dosya"):
            print(f"Ham çıktı: {r['cevap_dosya']}", file=sys.stderr)
        if r.get("cikis") != EXIT_YASAK:  # hatalı görev tanımı sürdürülmez, düzeltilir
            b = backlog_yaz([spec], kosu=spec.get("kosu"))
            print(f"Backlog: {b}  (sürdürmek için: dispatch.py par {b})", file=sys.stderr)
        return r.get("cikis", 1)
    m = r["meta"]
    if r.get("devir"):
        print(f"DEVİR: {r['devir']}")
    etiket_model = f"{r['model']}/{m['calisan_model']}" if m.get("calisan_model") else r["model"]
    print(f"[{etiket_model}] {r['sn']} sn, {m['cevap_karakter']} karakter"
          + (f", ${m['maliyet_usd']:.4f}" if m.get("maliyet_usd") else "")
          + (f", {m['ai_kredi']} AIC" if m.get("ai_kredi") is not None else "")
          + (f", kota öncesi %{m['kota_once']}" if m.get("kota_once") is not None else "")
          + (", sandbox" if m.get("sandbox") else "")
          + f"\nDosya: {r['cevap_dosya']}")
    if m["uretilen_dosyalar"]:
        print("Üretilen dosyalar:\n  " + "\n  ".join(m["uretilen_dosyalar"]))
    print("---")
    out = r["cevap"]
    print(out[:a.en_fazla] + (f"\n[...{len(out) - a.en_fazla} karakter kesildi, tamamı dosyada]" if len(out) > a.en_fazla else ""))
    return 0


def cmd_par(a):
    plan = json.loads(Path(a.plan).read_text())
    cat = katalog()
    limit = cat["esikler"]["en_fazla_paralel"]
    for s in plan:
        if a.kosu and not s.get("kosu"):
            s["kosu"] = a.kosu
        if a.tmux:
            s["tmux"] = True
        if "gorev_dosya" in s:
            s["gorev_dosya"] = str(Path(s["gorev_dosya"]).expanduser())
        for k in ("dosyalar", "korunan"):
            if s.get(k):
                s[k] = [str(Path(f).expanduser()) for f in s[k]]
    # Toplu bütçe denetimi: plan bütçeyi aşacaksa hiçbirini başlatma.
    for kosu in {s.get("kosu") for s in plan if s.get("kosu")}:
        butce = kosu_butce(kosu, cat, None if a.kuru else a.butce)
        planli = sum(1 for s in plan if s.get("kosu") == kosu and not s.get("zorla"))
        n = kosu_cagri_sayisi(kosu)
        if butce and not a.kuru and n + planli > butce:
            print(f"HATA: iş bütçesi aşılıyor: '{kosu}' işinde {n} çağrı var, plan {planli} ekliyor, "
                  f"üst sınır {butce}. Planı küçült veya --zorla.", file=sys.stderr)
            return EXIT_BUTCE
    for s in plan:
        s["_onceden_denetlendi"] = True
    with ThreadPoolExecutor(max_workers=limit) as ex:
        results = list(ex.map(lambda s: run_yedekli(s, a.kuru), plan))
    print(f"{'etiket':<18} {'model':<11} {'durum':<8} {'sn':>6}  dosya / hata")
    code = 0
    for r in results:
        durum = "ok" if r["ok"] else "HATA"
        if not r["ok"]:
            code = 1
        print(f"{r['etiket']:<18} {r['model']:<11} {durum:<8} {r.get('sn', '-'):>6}  "
              f"{r.get('cevap_dosya') or r.get('hata', '')}")
        if r.get("devir"):
            print(f"    devir: {r['devir']}")
        if r.get("meta", {}).get("uretilen_dosyalar"):
            print("    üretilen: " + ", ".join(r["meta"]["uretilen_dosyalar"]))
    if not a.kuru:
        kalan = [s for s, r in zip(plan, results) if not r["ok"] and r.get("cikis") != EXIT_YASAK]
        hatali = [r["etiket"] for r in results if r.get("cikis") == EXIT_YASAK]
        if hatali:
            print(f"Görev tanımı hatalı, backlog'a alınmadı (düzelt): {', '.join(hatali)}")
        b = backlog_yaz(kalan, kaynak=a.plan, kosu=a.kosu or next((s.get("kosu") for s in plan), None))
        if b and kalan:
            print(f"Backlog: {len(kalan)} iş {b} dosyasında. Sürdürmek için: dispatch.py par {b}")
        elif b:
            print(f"Backlog bitti, silindi: {b}")
    return code


def aile(model):
    return model.get("aile") or model["motor"]


def cmd_denetle(a):
    """İşçinin sonucunu farklı aileden, sıfır bağlamlı bir denetçiye çürütmesi için verir."""
    kaynak = Path(a.klasor).expanduser().resolve()
    try:
        meta = json.loads((kaynak / "meta.json").read_text())
        cevap = (kaynak / "cevap.txt").read_text()
    except (OSError, json.JSONDecodeError) as e:
        print(f"HATA: {kaynak} bir işçi klasörü değil ({e})", file=sys.stderr)
        return EXIT_YASAK
    gorev_dosya = kaynak / "gorev.txt"
    gorev = gorev_dosya.read_text() if gorev_dosya.exists() else "(görev kaydı yok: bu işçi eski sürümle çalıştı)"
    cat = katalog()["modeller"]
    isci_ailesi = aile(cat[meta["model"]]) if meta["model"] in cat else None
    secim = a.model
    if not secim:
        secim = next((m for m in katalog().get("denetci_sirasi", [])
                      if cat.get(m, {}).get("kullan", True) and aile(cat[m]) != isci_ailesi), None)
        if not secim:
            print("HATA: işçiden farklı aileden uygun denetçi bulunamadı; --model ver.", file=sys.stderr)
            return EXIT_YASAK
    if secim not in cat:
        print(f"HATA: katalogda yok: {secim}", file=sys.stderr)
        return EXIT_YASAK
    if aile(cat[secim]) == isci_ailesi and not a.zorla:
        print(f"HATA: denetçi ({secim}) işçiyle ({meta['model']}) aynı aileden ({isci_ailesi}). "
              "Farklı aile seç ya da --zorla.", file=sys.stderr)
        return EXIT_YASAK
    dosyalar = [f for f in meta.get("uretilen_dosyalar", []) if Path(f).is_file()]
    dosyalar += [str(kaynak / "is" / n) for n in meta.get("korunan", []) if (kaynak / "is" / n).is_file()]
    istem = (
        "Bağımsız denetçisin. Aşağıdaki görevi başka bir model yaptı. İşin onu yeniden yapmak değil, "
        "çürütmeye çalışmak.\n"
        "Hata: görev metniyle veya 'Bitti sayılır' ölçütüyle çelişen sonuç, uydurma olgu, çalışmayan kod, "
        "eksik bırakılan istek. Her bulguyu sınıflandır: kesin hata / kenar durumu / tarz. "
        "Hata olmayanı hata diye bildirme. Kanıtın yoksa 'belirsiz' de.\n"
        "İlk satıra yalnızca hükmü yaz: GEÇTİ, KALDI veya BELİRSİZ. Sonra en fazla 15 satır bulgu.\n"
        + (f"Özellikle bak: {a.odak}\n" if a.odak else "")
        + ("İşçinin ürettiği dosyalar çalışma klasöründe: " + ", ".join(Path(f).name for f in dosyalar) + "\n"
           if dosyalar else "")
        + f"\n=== GÖREV ===\n{gorev}\n\n=== İŞÇİNİN CEVABI ===\n{cevap}\n")
    spec = {"model": secim, "gorev": istem, "dosyalar": dosyalar, "bash": a.bash, "tmux": a.tmux or None,
            "kosu": a.kosu or meta.get("kosu"), "etiket": f"denetci-{meta.get('etiket', meta['model'])}"[:40],
            "zorla": a.zorla, "yedek": a.yedek, "butce": a.butce}
    r = run_yedekli({k: v for k, v in spec.items() if v is not None})
    if not r["ok"]:
        print(f"HATA (denetçi {r['model']}): {r.get('hata')}", file=sys.stderr)
        return r.get("cikis", 1)
    ilk = (r["cevap"].strip().splitlines() or [""])[0].upper().replace("İ", "I").replace("Ç", "C")
    hukum = next((t for k, t in (("KALDI", "KALDI"), ("GECTI", "GEÇTİ"), ("BELIRSIZ", "BELİRSİZ")) if k in ilk),
                 "BELİRSİZ")
    (Path(r["cevap_dosya"]).parent / "denetim.json").write_text(json.dumps(
        {"hukum": hukum, "denetlenen": str(kaynak), "isci_modeli": meta["model"], "denetci": r["model"]},
        ensure_ascii=False, indent=2))
    print(f"HÜKÜM: {hukum}  (işçi {meta['model']} / denetçi {r['model']}, {r['sn']} sn)\nDosya: {r['cevap_dosya']}\n---")
    print(r["cevap"][:a.en_fazla])
    return 0 if hukum == "GEÇTİ" else 6


def cmd_ledger(a):
    rows = read_ledger()
    if a.kosu:
        rows = [e for e in rows if e.get("kosu") == a.kosu]
    if a.dakika:
        rows = [e for e in rows if e.get("ts_epoch", 0) >= time.time() - a.dakika * 60]
    if a.son:
        rows = rows[-a.son:]
    if not rows:
        print("Kayıt yok.")
        return 0
    by = {}
    for e in rows:
        by.setdefault(e["model"], []).append(e)
    print(f"{'model':<12} {'çağrı':>5} {'ok%':>5} {'orta sn':>8} {'toplam $':>9} {'giriş tok':>10}")
    for k, v in sorted(by.items()):
        oks = sum(1 for e in v if e["ok"]) * 100 // len(v)
        med = statistics.median(e["sn"] for e in v)
        usd = sum(e.get("maliyet_usd") or 0 for e in v)
        tok = sum(e.get("giris_token") or 0 for e in v)
        print(f"{k:<12} {len(v):>5} {oks:>5} {med:>8} {usd:>9.4f} {tok:>10}")
    toplam_usd = sum(e.get("maliyet_usd") or 0 for e in rows)
    toplam_aic = sum(e.get("ai_kredi") or 0 for e in rows)
    aic_not = f", {toplam_aic:.4f} AIC" if toplam_aic else ""
    print(f"TOPLAM: {len(rows)} çağrı, ${toplam_usd:.4f}{aic_not} (agy çağrılarının maliyeti ölçülemez, 0 görünür)")
    return 0


def main():
    # goster, işçinin kendi tmux boru hattında çalışır; o yüzden derinlik kuralından muaf.
    if os.environ.get("ALT_AJAN_DEPTH") and sys.argv[1:2] != ["goster"]:
        print("Reddedildi: işçi ajan başka ajan başlatamaz (tek seviye kuralı).", file=sys.stderr)
        return EXIT_YASAK
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("quota")
    q.add_argument("--yenile", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--model", required=True)
    r.add_argument("--gorev")
    r.add_argument("--gorev-dosya")
    r.add_argument("--etiket")
    r.add_argument("--kosu", help="iş adı; iş başına çağrı bütçesi buna göre sayılır")
    r.add_argument("--butce", type=int, help="bu işin toplam çağrı bütçesi (planda belirlenir, iş adına kaydedilir)")
    r.add_argument("--dosyalar", nargs="*")
    r.add_argument("--korunan", nargs="*", help="salt okunur verilir; işçi değiştirirse sonuç geçersiz (testler için)")
    r.add_argument("--yedek", nargs="*", help="kota/limit hatasında sırayla denenecek modeller")
    r.add_argument("--hedef", help="kısa brif: ne istiyorsun")
    r.add_argument("--neden", help="kısa brif: ne için")
    r.add_argument("--sinir", action="append", help="kısa brif: asla/sınır (tekrar verilebilir)")
    r.add_argument("--bitti", help="kısa brif: bitince nasıl görünür, nasıl doğrulanır")
    r.add_argument("--yaz", action="store_true", help="agy/copilot: scratch klasörüne (is/) yazma izni ver (agy sandbox her zaman açık; --yaz yoksa is/ salt okunur)")
    r.add_argument("--bash", action="store_true", help="vibe: bash aracını aç (sandbox içinde)")
    r.add_argument("--sure", type=int)
    r.add_argument("--min-kota", type=int)
    r.add_argument("--zorla", action="store_true")
    r.add_argument("--kuru", action="store_true")
    r.add_argument("--en-fazla", type=int, default=6000)
    r.add_argument("--tmux", action="store_true", help="işçiyi 'isciler' tmux oturumunda canlı izlenebilir çalıştır")
    p = sub.add_parser("par")
    p.add_argument("plan")
    p.add_argument("--kosu")
    p.add_argument("--butce", type=int, help="bu işin toplam çağrı bütçesi (planda belirlenir, iş adına kaydedilir)")
    p.add_argument("--kuru", action="store_true")
    p.add_argument("--tmux", action="store_true")
    dn = sub.add_parser("denetle", help="işçi sonucunu farklı aileden sıfır bağlamlı denetçiye çürüttür")
    dn.add_argument("klasor", help="işçinin run klasörü (cevap.txt'nin bulunduğu yer)")
    dn.add_argument("--model", help="denetçi; verilmezse katalogdaki denetci_sirasi'ndan farklı aileden ilki")
    dn.add_argument("--yedek", nargs="*")
    dn.add_argument("--kosu")
    dn.add_argument("--butce", type=int, help="bu işin toplam çağrı bütçesi (planda belirlenir, iş adına kaydedilir)")
    dn.add_argument("--odak", help="denetçinin özellikle bakacağı şey")
    dn.add_argument("--bash", action="store_true", help="denetçi testleri çalıştırabilsin (vibe, sandbox)")
    dn.add_argument("--tmux", action="store_true")
    dn.add_argument("--zorla", action="store_true")
    dn.add_argument("--en-fazla", type=int, default=6000)
    lg = sub.add_parser("ledger")
    lg.add_argument("--kosu")
    lg.add_argument("--dakika", type=int)
    lg.add_argument("--son", type=int)
    iz = sub.add_parser("izle", help="işçi oturumuna bağlan (tmux -L isciler attach)")
    iz.add_argument("--temizle", action="store_true", help="biten pencereleri kapat")
    g = sub.add_parser("goster", help="(iç kullanım) akış olaylarını okunur satırlara çevirir")
    g.add_argument("motor", choices=["vibe", "agy", "copilot"])
    a = ap.parse_args()
    if a.cmd == "run" and not (a.gorev or a.gorev_dosya or a.hedef):
        ap.error("run için --gorev, --gorev-dosya veya --hedef/--bitti gerekli")
    return {"quota": cmd_quota, "run": cmd_run, "par": cmd_par, "ledger": cmd_ledger,
            "izle": cmd_izle, "goster": cmd_goster, "denetle": cmd_denetle}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
