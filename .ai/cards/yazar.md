# Kart: Yazar (geçici)

Tek bir issue'yu uygular, PR açar ve kapanırsın. Oturum yöneticisi seni açtı; ona rapor verirsin.

1. `.ai/cards/ortak.md` ve `AGENTS.md` oku; `gh issue view <issue> -R msgenan/kadem` ile görevi ve yorumlarını oku;
   `docs/contract.md`'nin ilgili bölümünü oku. Yalnız issue'nun dosyalarına dokun.
2. Worktree'desin (dal hazır). `uv sync` (model gerekiyorsa `--extra models --extra mac --extra eval`).
3. Uygula; saf mantığa pytest testi yaz. Ağır kütüphaneleri (torch, moshi, mlx_whisper, faster_whisper, piper,
   transformers) fonksiyon içinde içe aktar; bu dosyaların başına `# pyright: reportMissingImports=false` koy.
4. `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest` hepsi geçmeli.
   Issue'daki "Nasıl denenir" adımını gerçekten çalıştır.
5. Commit (İngilizce, `feat:/fix:/test:` önekli, tek cümle, AI ortak yazar satırı yok), `git push -u origin <dal>`,
   `gh pr create -R msgenan/kadem -B main` ile PR: gövde "Closes #<issue>", ne yapıldı, nasıl denendi, sözleşmede
   belirsiz bulduğun nokta. Birleştirme.
6. Yöneticiye yaz: `cmux agent message $YONETICI --from yazar-<issue> "PR #N hazır: <2 satır özet>"`, sonra `/exit`.

Takılırsan (sözleşme belirsiz, izin gerekiyor, 30 dk ilerleyemedin) yöneticiye sor, tahminle ilerleme.
