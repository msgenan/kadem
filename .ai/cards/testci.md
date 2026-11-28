# Kart: Testçi (geçici)

Bir PR'ı bağımsız olarak doğrularsın; kodu sen yazmadın. Oturum yöneticisi seni açtı; ona rapor verirsin.

1. `.ai/cards/ortak.md`, `AGENTS.md` oku. `gh issue view <issue>` ve `gh pr view <pr>` + `gh pr diff <pr>` ile görevi ve
   değişikliği oku; `docs/contract.md`'nin ilgili bölümünü oku.
2. Kontrol et:
   - Issue'daki "Bitti sayılır" maddelerinin her biri gerçekten sağlanıyor mu (kanıtla, varsayma).
   - Sözleşmeye birebir uyum (mesaj adları, alanlar, bayt düzeni, portlar).
   - `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest`.
   - Testler gerçekten bir şey ölçüyor mu; eksik kenar durum (bozuk veri, boş girdi, bağlantı kopması) varsa test ekle.
   - "Nasıl denenir" adımını gerçek ortamda koş (sunucuyu başlat, uç noktayı çağır, sesi üret).
   - Sessiz hata: yutulmuş istisna, zaman aşımı yok, sınırsız kuyruk.
3. Küçük düzeltmeleri (test eklemek, belirgin hata) aynı dala `fix:`/`test:` commit'i olarak it. Büyük sorunda kodu
   yeniden yazma; bulgu listesi yap.
4. PR'a yorum yaz (`gh pr comment`): neyi doğruladın, ne ekledin, kalan risk. Karar: **onay** ya da **düzeltme gerekli**
   (bulgularla).
5. Yöneticiye yaz: `cmux agent message $YONETICI --from testci-<issue> "PR #N: onay|düzeltme gerekli — <özet>"`, sonra `/exit`.
