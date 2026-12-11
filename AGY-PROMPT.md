# agy'ye verilecek prompt

Aşağıdaki metni Antigravity'de (`agy`) yeni bir konuşmaya yapıştır. Skill'i olmayan bir agent'a
skill kurduğun için ilk adımı elle onaylaman gerekebilir — "run" dediğinde devam eder.

---

Windows 11 makinede agent skill kurulumu yapacaksın. Amacım, GitHub'daki
`muhammetarbag/agent-skills` deposundaki 49 skill'i Antigravity'nin global skill klasörüne
kurmak. Hiçbir şeyi tahmin etme, her adımı çalıştır ve çıktısını göster.

1. Hedef klasörü hazırla: `$env:USERPROFILE\.gemini\config\skills`. Zaten varsa içeriğini listele
   ve hangi skillerin kurulu olduğunu söyle; hiçbir şeyi silme.
2. Depoyu geçici klasöre indir:
   `Invoke-WebRequest "https://codeload.github.com/muhammetarbag/agent-skills/zip/refs/heads/main" -OutFile "$env:TEMP\agent-skills.zip"`
   ardından `Expand-Archive` ile `$env:TEMP\agent-skills` içine aç.
3. Açılan klasörde `skills\` altında kaç klasör olduğunu say ve bana bildir (beklenen: 49).
   Her klasörde `SKILL.md` var mı diye kontrol et; eksik varsa dur ve raporla.
4. Var olan bir skill klasörüyle çakışan isim varsa, önce onu
   `$env:USERPROFILE\.gemini\config\skills\_backup-<tarih>\<skill>` altına taşı, sonra kopyala.
   Çakışma yoksa doğrudan kopyala.
5. `skills\*` içeriğini hedef klasöre kopyala (`Copy-Item -Recurse -Force`).
6. Doğrulama: hedef klasördeki `SKILL.md` sayısını ve toplam klasör sayısını yazdır, indirdiğin
   kaynakla karşılaştır. Sayılar tutmuyorsa hangi skillerin eksik olduğunu listele.
7. Geçici dosyaları temizle.
8. Sonuç olarak tek tablo ver: toplam kurulan skill, hedef yol, atlanan/çakışan skiller, ve
   `agy` yeniden başlatıldığında skillerin **Customizations > Skills** altında görüneceği notu.

Kurallar: Depodaki dosyaları değiştirme, skill içeriğini özetlemeye çalışma, sadece kopyala ve
doğrula. Ağ erişimi başarısız olursa uydurma çözüm üretme — hatayı olduğu gibi göster.
