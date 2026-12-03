#!/usr/bin/env python3
"""Buton / metin ("Gönder") A/B testinin sonucu. Yalnız okur.

Kişinin kolu, Worker'daki gibi sha256("ab|<kimlik>") ilk 8 baytının son hex hanesinden hesaplanır (tek → metin).
Kullanım:  python3 ab-analiz.py <başlangıç, epoch ms>   (deploy anı; verilmezse ab_test açılışından sonrası sayılmaz)
"""
import hashlib, json, subprocess, sys, time

bas = int(sys.argv[1])
sorgu = f"""SELECT k.igsid, k.ilk, (SELECT MIN(t.zaman) FROM teslimler t WHERE t.igsid = k.igsid AND t.zaman >= k.ilk) AS teslim
FROM kisiler k WHERE k.kaynak = 'yorum' AND k.ilk >= {bas}"""
cikti = subprocess.run(["npx", "wrangler", "d1", "execute", "yeklab-dm", "--remote", "--json", "--command", sorgu],
                       capture_output=True, text=True, check=True).stdout
satirlar = json.loads(cikti)[0]["results"]
simdi = time.time() * 1000


def kol(kimlik):
    return "metin" if int(hashlib.sha256(f"ab|{kimlik}".encode()).digest()[:8].hex()[-1], 16) % 2 else "buton"


for ad in ("buton", "metin"):
    v = [r for r in satirlar if kol(r["igsid"]) == ad]
    if not v:
        print(f"{ad}: henüz kimse yok"); continue
    t = sum(1 for r in v if r["teslim"])
    print(f"\n{ad}: {len(v)} kişi, link alan {t} (%{100 * t / len(v):.1f})")
    for saat in (0.5, 1, 2, 6, 24):
        uygun = [r for r in v if simdi - r["ilk"] >= saat * 36e5]
        n = sum(1 for r in uygun if r["teslim"] and r["teslim"] - r["ilk"] <= saat * 36e5)
        if uygun:
            print(f"  {saat:g} sa içinde: {n}/{len(uygun)} = %{100 * n / len(uygun):.1f}")
