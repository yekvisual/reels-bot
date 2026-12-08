#!/usr/bin/env python3
"""Claude Code PreToolUse kancası (iki hesabın ~/.claude*/settings.json'unda kayıtlı).

Bash komutunda `wrangler deploy` / `wrangler versions deploy` geçiyor ve iş DM Worker'a (yeklab-dm)
dokunuyorsa deploy-kontrol.py'yi çalıştırır; geçmezse komutu engeller (çıkış 2).
Başka bir dm-worker kopyasından deploy da engellenir. Ayrıntı: deploy-kontrol.py başı.
"""
import json, os, re, subprocess, sys

KANONIK = "/Users/yunusemrekaplan/Desktop/reels-bot.nosync/dm-worker"

try:
    girdi = json.load(sys.stdin)
except Exception:
    sys.exit(0)
komut = (girdi.get("tool_input") or {}).get("command") or ""
if not re.search(r"wrangler(\s+\S+)*?\s+(versions\s+)?deploy\b", komut):
    sys.exit(0)

cwd = girdi.get("cwd") or os.getcwd()
# Komut içindeki `cd <yol>` hedeflerini de hesaba kat
dizinler = [cwd] + [os.path.join(cwd, os.path.expanduser(d.strip("'\""))) for d in re.findall(r"\bcd\s+(\"[^\"]+\"|'[^']+'|\S+)", komut)]


def yeklab_dm_mi(d):
    try:
        return re.search(r'^name\s*=\s*"yeklab-dm"', open(os.path.join(d, "wrangler.toml")).read(), re.M) is not None
    except OSError:
        return False


ilgili = [d for d in dizinler if yeklab_dm_mi(d)]
if not ilgili and not re.search(r"dm-worker|yeklab-dm", komut):
    sys.exit(0)

for d in ilgili:
    if os.path.realpath(d) != os.path.realpath(KANONIK):
        print(f"DEPLOY ENGELLENDİ: {d} canlı kod yolu değil. DM Worker yalnız {KANONIK} içinden "
              f"`npm run deploy` ile yayınlanır.", file=sys.stderr)
        sys.exit(2)

s = subprocess.run([sys.executable, os.path.join(KANONIK, "deploy-kontrol.py")], capture_output=True, text=True)
if s.returncode != 0:
    print((s.stderr or s.stdout).strip() or "deploy-kontrol.py başarısız", file=sys.stderr)
    sys.exit(2)
sys.exit(0)
