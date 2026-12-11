# agent-skills

Muhammet'in kişisel agent skill paketi. 49 skill, Antigravity (`agy`), Vibe, Claude Code ve
`.agents/skills` okuyan her agent için. `omarchy-*` ve Vibe eklenti skilleri dahil değildir.

| | |
| --- | --- |
| Skill sayısı | 49 (`MANIFEST.md` içinde tam liste) |
| Boyut | ~31 MB, ~1000 dosya |
| Kaynak | `~/.agents/skills` (Linux makineden paketlendi) |
| Lisans | Karışık — üçüncü taraf skillerin kendi `LICENSE` dosyaları korunmuştur |

## Windows 11 · tek komut (Antigravity CLI / agy)

PowerShell aç ve çalıştır:

```powershell
irm https://raw.githubusercontent.com/muhammetarbag/agent-skills/main/install.ps1 | iex
```

Kurulum yeri: `%USERPROFILE%\.gemini\config\skills` — agy'nin global skill klasörü.
Var olan skill klasörleri silinmez, `_backup-<tarih>` altına taşınır.
Sonra yeni bir terminal açıp `agy` çalıştır; skiller **Customizations > Skills** altında görünür.

### Seçenekler

```powershell
# Sadece ne kurulacağını göster
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/muhammetarbag/agent-skills/main/install.ps1))) -List

# Birden fazla agent'a kur (agy + Claude Code + paylaşılan .agents klasörü)
.\install.ps1 -Target "$HOME\.gemini\config\skills","$HOME\.claude\skills","$HOME\.agents\skills"

# Yedek almadan üzerine yaz
.\install.ps1 -KeepBackup $false
```

## Zip ile kurulum (repo public olmayacaksa)

1. `agent-skills.zip` dosyasını makineye kopyala (USB, OneDrive, Syncthing, ne varsa).
2. Sağ tık → **Extract All** (PowerShell'in `Expand-Archive`'ı ile de açabilirsin).
3. Klasörde PowerShell aç:

```powershell
Set-ExecutionPolicy -Scope Process Bypass -Force
.\install.ps1
```

PowerShell scripti hiç çalıştırmak istemiyorsan elle kopyalama da yeterli — agy'nin beklediği tek
şey klasör yapısı:

```powershell
New-Item -ItemType Directory -Force "$HOME\.gemini\config\skills" | Out-Null
Copy-Item .\skills\* "$HOME\.gemini\config\skills" -Recurse -Force
```

## agy'ye prompt olarak vermek

`AGY-PROMPT.md` içindeki metni agy'ye yapıştır; indirme + kopyalama + doğrulamayı kendisi yapar.

## Linux / macOS

```bash
git clone <repo> ~/src/agent-skills
cd ~/src/agent-skills && ./install.sh                 # -> ~/.agents/skills
./install.sh ~/.agents/skills ~/.claude/skills        # çoklu hedef
```

Vibe'ın `~/.vibe/skills` klasörüne symlink kurmak istersen:

```bash
for d in ~/.agents/skills/*/; do ln -sfn "$d" ~/.vibe/skills/"$(basename "$d")"; done
```

## Kaldırma

```powershell
Get-ChildItem "$HOME\.gemini\config\skills" -Directory |
  Where-Object { $_.Name -notlike '_backup-*' -and (Test-Path (Join-Path $_.FullName 'SKILL.md')) } |
  Remove-Item -Recurse -Force
```

## Notlar

- Üçüncü taraf skillerin lisansları kendi klasörlerinde (`archify`, `cloudflare-deploy`,
  `jupyter-notebook`, `mcp-builder`, `ui-styling`, `webapp-testing`, `devlet-arsivleri-soykutugu`).
  Public repo yaparsan bu lisansları silme; MIT olanlar korunur, ATIF gerekenler README'de kalsın.
- Birkaç skill macOS/Linux araçlarına bağlı: `avenox-video` / `avenox-graphics` (mlx-whisper,
  melt, HyperFrames), `llama-cpp`, `whisper`. Windows'ta yüklenir ama komutları çalışmaz —
  zarar vermez, sadece o skiller tetiklendiğinde ortamı kontrol eder.
- `devlet-arsivleri-soykutugu` üçüncü taraf bir repodan geliyor
  (`shnfatih-hash/devlet-arsivleri-soykutugu`), kendi `.git` klasörü paket dışında bırakıldı.
