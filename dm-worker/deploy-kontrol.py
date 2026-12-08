#!/usr/bin/env python3
"""Deploy kilidi: koddaki tablo/sütunlar canlı D1'de yoksa deploy'u durdurur.

8 Aralık 2026: canlı veritabanı v1 iken 2.0 kodu deploy edildi, Worker 12 dakika her dakika
"no such table" ile çöktü. Bu betik o tür uyuşmazlığı deploy'dan önce yakalar.

Kontroller:
  1. Betik tek canlı kod yolundan mı çalışıyor (başka kopyadan deploy yok).
  2. schema.sql'deki her tablo ve sütun canlı D1'de var mı.
  3. src/*.ts içindeki SQL'lerin andığı her tablo canlı D1'de var mı.
Eksik varsa önce geçiş (ALTER/CREATE) uzak D1'de çalıştırılmalı, sonra deploy.

Çalıştırma: npm run deploy (predeploy olarak kendiliğinden) ya da python3 deploy-kontrol.py
"""
import json, os, re, subprocess, sys

KANONIK = "/Users/yunusemrekaplan/Desktop/reels-bot.nosync/dm-worker"
DB = "yeklab-dm"
burasi = os.path.dirname(os.path.realpath(__file__))


def dur(mesaj):
    print(f"\n✋ DEPLOY DURDURULDU: {mesaj}\n", file=sys.stderr)
    sys.exit(1)


if os.path.realpath(burasi) != os.path.realpath(KANONIK):
    dur(f"Bu kopya ({burasi}) canlı kod yolu değil. Tek canlı kod: {KANONIK}")

# --- Koddan beklenenler --------------------------------------------------------------
sema = open(os.path.join(burasi, "schema.sql"), encoding="utf-8").read()
sema = re.sub(r"--[^\n]*", "", sema)
beklenen: dict[str, set[str]] = {}
for ad, govde in re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)\s*\((.*?)\);", sema, re.S):
    sutunlar = set()
    derinlik, parca, parcalar = 0, "", []
    for ch in govde:  # virgülleri yalnız en dış düzeyde böl (DEFAULT (...) gibi ifadeler için)
        derinlik += (ch == "(") - (ch == ")")
        if ch == "," and derinlik == 0:
            parcalar.append(parca); parca = ""
        else:
            parca += ch
    parcalar.append(parca)
    for p in parcalar:
        ilk = p.strip().split()[0] if p.strip() else ""
        if ilk and ilk.upper() not in {"PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "CONSTRAINT"}:
            sutunlar.add(ilk)
    beklenen[ad] = sutunlar
for ad, sutun in re.findall(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", sema):
    beklenen.setdefault(ad, set()).add(sutun)

kod = ""
for kok, _, dosyalar in os.walk(os.path.join(burasi, "src")):
    for d in dosyalar:
        if d.endswith(".ts"):
            kod += open(os.path.join(kok, d), encoding="utf-8").read()
kodTablolari = set(re.findall(r"\b(?:FROM|INTO|UPDATE|JOIN)\s+(\w+)", kod))
kodTablolari -= {"sqlite_master", "pragma_table_info", "excluded"}
# Kelimeyle başlayan Türkçe cümleler ("from" vb.) karışmasın: yalnız küçük harf/alt çizgi tablo adları
kodTablolari = {t for t in kodTablolari if re.fullmatch(r"[a-z_]+", t)}

# --- Canlı D1 ------------------------------------------------------------------------
sorgu = ("SELECT m.name t, p.name c FROM sqlite_master m JOIN pragma_table_info(m.name) p "
         "WHERE m.type='table' AND m.name NOT LIKE 'sqlite%' AND m.name NOT LIKE '\\_cf%' ESCAPE '\\'")
try:
    cikti = subprocess.run(["npx", "wrangler", "d1", "execute", DB, "--remote", "--json", "--command", sorgu],
                           cwd=burasi, capture_output=True, text=True, timeout=120).stdout
    satirlar = json.loads(cikti)[0]["results"]
except Exception as e:  # ağ yoksa güvenli taraf: deploy yok
    dur(f"Canlı veritabanı şeması okunamadı ({e}). İnternet/wrangler girişini kontrol edin.")

canli: dict[str, set[str]] = {}
for r in satirlar:
    canli.setdefault(r["t"], set()).add(r["c"])

eksik = []
for t, sutunlar in sorted(beklenen.items()):
    if t not in canli:
        eksik.append(f"tablo yok: {t} (schema.sql)")
    else:
        eksik += [f"sütun yok: {t}.{s}" for s in sorted(sutunlar - canli[t])]
eksik += [f"tablo yok: {t} (kodda kullanılıyor)" for t in sorted(kodTablolari - set(canli) - set(beklenen))]

if eksik:
    dur("Kod canlı veritabanıyla uyuşmuyor:\n  - " + "\n  - ".join(eksik)
        + "\nÖnce geçişi uzak D1'de çalıştırın (npx wrangler d1 execute yeklab-dm --remote --file=...), sonra deploy.")

print(f"✓ Deploy kontrolü geçti: {len(beklenen)} tablo, kodun andığı {len(kodTablolari)} tablo canlı D1'de var.")
