#!/usr/bin/env python3
"""Instagram Reels otomatik paylaşım botu.

videos/ klasöründeki sıradaki (henüz paylaşılmamış) videoyu resmi Instagram
API'si ile Reels olarak paylaşır ve posted.json'a kaydeder.

Kullanım:
    python publish.py              # sıradaki videoyu paylaş
    python publish.py --check      # token / hesap / kota kontrolü
    python publish.py --dry-run    # ne paylaşılacağını göster, paylaşma
    python publish.py --file videos/ornek.mp4   # belirli bir videoyu paylaş
    python publish.py --karusel kaydirmali/001_bir-yil   # klasördeki 01, 02, … karelerini kaydırmalı post yap
    python publish.py --hikaye hikaye/2026-11-02_terra.mp4  # story (video ya da jpg; bağlantı çıkartması API'de yok)
"""

import argparse
import re
import subprocess
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent
VIDEOS_DIR = ROOT / "videos"
POSTED_FILE = ROOT / "posted.json"
VIDEO_EXTS = {".mp4", ".mov"}


def load_dotenv():
    """Yerel kullanım için .env dosyasını okur (GitHub'da secrets kullanılır)."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class Config:
    def __init__(self):
        self.token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
        if not self.token:
            sys.exit("HATA: IG_ACCESS_TOKEN tanımlı değil (.env veya GitHub secret).")
        # instagram = Instagram Login (graph.instagram.com, Facebook sayfası gerekmez)
        # facebook  = Facebook Login (graph.facebook.com, IG hesabı bir FB sayfasına bağlı)
        self.api = os.environ.get("IG_API", "instagram").lower()
        self.version = os.environ.get("GRAPH_VERSION", "v26.0")
        self.host = "https://graph.facebook.com" if self.api == "facebook" else "https://graph.instagram.com"
        self.user_id = os.environ.get("IG_USER_ID", "").strip()
        # url       = Instagram videoyu herkese açık bir URL'den indirir
        # resumable = video doğrudan dosyadan yüklenir (yalnızca IG_API=facebook)
        default_mode = "resumable" if self.api == "facebook" else "url"
        self.upload_mode = os.environ.get("UPLOAD_MODE", default_mode).lower()
        self.video_base_url = os.environ.get("VIDEO_BASE_URL", "").strip()
        if not self.video_base_url and os.environ.get("GITHUB_REPOSITORY"):
            repo = os.environ["GITHUB_REPOSITORY"]
            branch = os.environ.get("GITHUB_REF_NAME", "main")
            self.video_base_url = f"https://raw.githubusercontent.com/{repo}/{branch}/"
        self.share_to_feed = os.environ.get("SHARE_TO_FEED", "true").lower() != "false"


class InstagramAPI:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def _url(self, path):
        return f"{self.cfg.host}/{self.cfg.version}/{path}"

    def _handle(self, resp):
        try:
            data = resp.json()
        except ValueError:
            resp.raise_for_status()
            raise
        if resp.status_code >= 400 or "error" in data:
            err = data.get("error", data)
            raise RuntimeError(f"Instagram API hatası ({resp.status_code}): {json.dumps(err, ensure_ascii=False)}")
        return data

    def get(self, path, **params):
        params["access_token"] = self.cfg.token
        return self._handle(requests.get(self._url(path), params=params, timeout=60))

    def post(self, path, **data):
        data["access_token"] = self.cfg.token
        return self._handle(requests.post(self._url(path), data=data, timeout=120))

    def user_id(self):
        if self.cfg.user_id:
            return self.cfg.user_id
        if self.cfg.api == "facebook":
            sys.exit("HATA: IG_API=facebook için IG_USER_ID tanımlanmalı.")
        me = self.get("me", fields="user_id,username")
        self.cfg.user_id = str(me.get("user_id") or me["id"])
        return self.cfg.user_id

    def account_info(self):
        uid = self.user_id()
        info = self.get(uid, fields="username,account_type,media_count")
        limit = self.get(f"{uid}/content_publishing_limit", fields="config,quota_usage")
        return info, limit

    def create_reel_container(self, video: Path, caption: str):
        uid = self.user_id()
        params = {
            "media_type": "REELS",
            "caption": caption,
            "share_to_feed": "true" if self.cfg.share_to_feed else "false",
        }
        # Kapak karesi: videonun yanında <ad>.kapak dosyası varsa içindeki milisaniye (ör. 17000)
        kapak = video.with_suffix(".kapak")
        if kapak.exists() and kapak.read_text().strip().isdigit():
            params["thumb_offset"] = kapak.read_text().strip()
        if self.cfg.upload_mode == "resumable":
            params["upload_type"] = "resumable"
        else:
            params["video_url"] = self.public_url(video)
        return self.post(f"{uid}/media", **params)["id"]

    def public_url(self, video: Path):
        if not self.cfg.video_base_url:
            sys.exit(
                "HATA: UPLOAD_MODE=url için VIDEO_BASE_URL gerekli "
                "(GitHub Actions'ta herkese açık repoda otomatik ayarlanır)."
            )
        rel = video.relative_to(ROOT).as_posix()
        return self.cfg.video_base_url.rstrip("/") + "/" + quote(rel)

    def upload_file(self, container_id: str, video: Path):
        url = f"https://rupload.facebook.com/ig-api-upload/{self.cfg.version}/{container_id}"
        headers = {
            "Authorization": f"OAuth {self.cfg.token}",
            "offset": "0",
            "file_size": str(video.stat().st_size),
        }
        with video.open("rb") as fh:
            resp = requests.post(url, headers=headers, data=fh, timeout=900)
        data = self._handle(resp)
        if not data.get("success", True):
            raise RuntimeError(f"Yükleme başarısız: {data}")

    def wait_until_ready(self, container_id: str, timeout_s=900, interval_s=20):
        deadline = time.time() + timeout_s
        while True:
            data = self.get(container_id, fields="status_code,status")
            code = data.get("status_code")
            print(f"  durum: {code}")
            if code == "FINISHED":
                return
            if code in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Video işlenemedi: {data.get('status', code)}")
            if time.time() > deadline:
                raise RuntimeError("Video işleme zaman aşımına uğradı.")
            time.sleep(interval_s)

    def create_carousel_container(self, folder: Path, caption: str):
        """Klasördeki .jpg/.mp4 kareleri ad sırasıyla (01, 02, …) kaydırmalı posta çevirir."""
        uid = self.user_id()
        items = sorted(p for p in folder.iterdir() if p.suffix.lower() in {".jpg", ".jpeg"} | VIDEO_EXTS
                       and p.stem[:2].isdigit())
        if not 2 <= len(items) <= 20:
            sys.exit(f"HATA: kaydırmalı post 2–20 kare olmalı, {folder} içinde {len(items)} var.")
        children = []
        for item in items:
            params = {"is_carousel_item": "true"}
            if item.suffix.lower() in VIDEO_EXTS:
                params.update(media_type="VIDEO", video_url=self.public_url(item))
            else:
                params["image_url"] = self.public_url(item)
            cid = self.post(f"{uid}/media", **params)["id"]
            print(f"  {item.name}: {cid}")
            if item.suffix.lower() in VIDEO_EXTS:
                self.wait_until_ready(cid, interval_s=10)
            children.append(cid)
        return self.post(f"{uid}/media", media_type="CAROUSEL", children=",".join(children), caption=caption)["id"]

    def create_story_container(self, item: Path):
        uid = self.user_id()
        if item.suffix.lower() in VIDEO_EXTS:
            return self.post(f"{uid}/media", media_type="STORIES", video_url=self.public_url(item))["id"]
        return self.post(f"{uid}/media", media_type="STORIES", image_url=self.public_url(item))["id"]

    def publish(self, container_id: str):
        uid = self.user_id()
        media_id = self.post(f"{uid}/media_publish", creation_id=container_id)["id"]
        try:
            permalink = self.get(media_id, fields="permalink").get("permalink")
        except RuntimeError:
            permalink = None
        return media_id, permalink


def load_posted():
    if POSTED_FILE.exists():
        return json.loads(POSTED_FILE.read_text(encoding="utf-8"))
    return []


def save_posted(entries):
    POSTED_FILE.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def next_video(posted):
    done = {e["file"] for e in posted}
    candidates = sorted(
        p for p in VIDEOS_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTS
    ) if VIDEOS_DIR.exists() else []
    for video in candidates:
        if video.relative_to(ROOT).as_posix() not in done:
            return video
    return None


# --- DM otomasyonu (dm-worker) --------------------------------------------------------------
DM_WORKER_URL = os.environ.get("DM_WORKER_URL", "https://yeklab-dm.yeklab.workers.dev").rstrip("/")
# Açıklamadaki "yorumlara X yaz" kalıbı (dm.py ile aynı)
CTA = re.compile(r"yorumlara\s+[\"“”'‘’]?([^\s\"“”'‘’,.!]+)[\"“”'‘’]?\s+yaz", re.I)


def dm_anahtari():
    """Worker'ın dış API anahtarı: GitHub'da DM_WORKER_ANAHTAR secret'ı, Mac'te Keychain (reels-bot-dm)."""
    anahtar = os.environ.get("DM_WORKER_ANAHTAR", "").strip()
    if anahtar:
        return anahtar
    try:
        return subprocess.run(
            ["security", "find-generic-password", "-a", "yekvisual/reels-bot", "-s", "reels-bot-dm", "-w"],
            capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def dm_kurali_kur(media_id: str, rel: str, caption: str, user_id: str):
    """Paylaşımdan hemen sonra Worker'a kuralı gönderir: dm/kurallar.json'da kayıt varsa linkler aktif kural olur,
    yoksa ama açıklamada "yorumlara X yaz" varsa kural pasif açılır ve bildirim gider. Hata paylaşımı başarısız saymaz."""
    anahtar = dm_anahtari()
    if not anahtar:
        print("  DM kuralı: anahtar yok (DM_WORKER_ANAHTAR / Keychain reels-bot-dm), atlandı")
        return
    kayit, takip = {}, True
    try:
        kurallar = json.loads((ROOT / "dm" / "kurallar.json").read_text(encoding="utf-8"))
        takip = kurallar.get("takip_sart", True)
        for k in kurallar.get("paylasimlar", []):
            if k.get("video") == rel or k.get("klasor") == rel or (k.get("aciklama") and k["aciklama"] in caption):
                kayit = k
                break
    except (OSError, ValueError) as exc:
        print(f"  UYARI dm/kurallar.json okunamadı: {exc}")
    kelimeler = kayit.get("anahtar") or [m.group(1) for m in CTA.finditer(caption)]
    govde = {
        "hesap": user_id, "medya": media_id, "aciklama": caption, "anahtar": ", ".join(kelimeler),
        "baslik": kayit.get("baslik", ""), "icerik": kayit.get("icerik", ""), "takip_sart": kayit.get("takip_sart", takip),
    }
    try:
        r = requests.post(f"{DM_WORKER_URL}/api/disari/kural", json=govde,
                          headers={"Authorization": f"Bearer {anahtar}"}, timeout=30)
        v = r.json() if r.content else {}
        if r.ok:
            print(f"  DM kuralı: {v.get('durum')}" + (" (kelime var, link yok → panelden içerik girin)" if v.get("durum") == "pasif" else ""))
        else:
            print(f"  UYARI DM kuralı kurulamadı: {v.get('hata', r.status_code)}")
    except (requests.RequestException, ValueError) as exc:
        print(f"  UYARI DM kuralı kurulamadı: {exc}")


def caption_for(video: Path):
    sidecar = video.with_suffix(".txt")
    if sidecar.exists():
        return sidecar.read_text(encoding="utf-8").strip()
    return os.environ.get("DEFAULT_CAPTION", "")


def main():
    parser = argparse.ArgumentParser(description="Instagram Reels otomatik paylaşım")
    parser.add_argument("--check", action="store_true", help="token ve hesap kontrolü")
    parser.add_argument("--dry-run", action="store_true", help="paylaşmadan sıradaki videoyu göster")
    parser.add_argument("--file", default=os.environ.get("REEL_FILE") or None, help="belirli bir video")
    parser.add_argument("--karusel", default=os.environ.get("KARUSEL_DIR") or None,
                        help="kaydırmalı post klasörü (kareler 01.jpg, 02.mp4 …, açıklama aciklama.txt)")
    parser.add_argument("--hikaye", default=os.environ.get("HIKAYE_FILE") or None,
                        help="story olarak paylaşılacak video ya da jpg")
    args = parser.parse_args()

    load_dotenv()
    posted = load_posted()

    if args.hikaye:
        item = (ROOT / args.hikaye).resolve()
        rel = item.relative_to(ROOT).as_posix()
        if rel in {e["file"] for e in posted}:
            sys.exit(f"HATA: {rel} zaten paylaşılmış (posted.json).")
        if args.dry_run:
            print(f"Story: {rel} ({item.stat().st_size / 1_048_576:.1f} MB)")
            return
        api = InstagramAPI(Config())
        print(f"Story hazırlanıyor: {rel}")
        container_id = api.create_story_container(item)
        api.wait_until_ready(container_id, interval_s=5)
        media_id, permalink = api.publish(container_id)
        print(f"Story paylaşıldı: {permalink or media_id}")
        posted.append({"file": rel, "tur": "hikaye", "media_id": media_id, "permalink": permalink,
                       "posted_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        save_posted(posted)
        return

    if args.karusel:
        folder = (ROOT / args.karusel).resolve()
        rel = folder.relative_to(ROOT).as_posix()
        if rel in {e["file"] for e in posted}:
            sys.exit(f"HATA: {rel} zaten paylaşılmış (posted.json).")
        caption = (folder / "aciklama.txt").read_text(encoding="utf-8").strip()
        if args.dry_run:
            print(f"Kaydırmalı post: {rel}\nAçıklama: {caption!r}")
            return
        api = InstagramAPI(Config())
        print(f"Kaydırmalı post hazırlanıyor: {rel}")
        container_id = api.create_carousel_container(folder, caption)
        api.wait_until_ready(container_id, interval_s=5)
        media_id, permalink = api.publish(container_id)
        print(f"Paylaşıldı: {permalink or media_id}")
        dm_kurali_kur(media_id, rel, caption, api.cfg.user_id if hasattr(api, "cfg") else "")
        posted.append({"file": rel, "media_id": media_id, "permalink": permalink,
                       "posted_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        save_posted(posted)
        return

    if args.file:
        video = (ROOT / args.file).resolve()
        if not video.exists():
            sys.exit(f"HATA: dosya bulunamadı: {args.file}")
    else:
        video = next_video(posted)

    if args.dry_run:
        if not video:
            print("Sırada paylaşılacak video yok.")
            return
        print(f"Sıradaki video : {video.relative_to(ROOT)}")
        print(f"Boyut          : {video.stat().st_size / 1_048_576:.1f} MB")
        print(f"Açıklama       : {caption_for(video)!r}")
        return

    cfg = Config()
    api = InstagramAPI(cfg)

    if args.check:
        # Token'ın yalnızca türünü gösterir (ilk 4 karakter + uzunluk), değerini değil
        print(f"Token   : {cfg.token[:4]}… ({len(cfg.token)} karakter)")
        if cfg.api == "instagram" and not cfg.token.startswith("IG"):
            print("UYARI   : Instagram Login token'ları genelde 'IG' ile başlar; "
                  "'EA' ile başlıyorsa Facebook token'ıdır, sayılardan oluşuyorsa App ID/Secret'tır.")
        info, limit = api.account_info()
        print(f"Hesap   : @{info.get('username')} ({info.get('account_type')})")
        print(f"Gönderi : {info.get('media_count')}")
        print(f"Kota    : {json.dumps(limit.get('data', limit), ensure_ascii=False)}")
        return

    if not video:
        print("Sırada paylaşılacak video yok. videos/ klasörüne yeni video ekleyin.")
        return

    rel = video.relative_to(ROOT).as_posix()
    caption = caption_for(video)
    print(f"Paylaşılıyor: {rel} ({video.stat().st_size / 1_048_576:.1f} MB)")

    container_id = api.create_reel_container(video, caption)
    print(f"  container: {container_id}")
    if cfg.upload_mode == "resumable":
        print("  dosya yükleniyor...")
        api.upload_file(container_id, video)
    api.wait_until_ready(container_id)
    media_id, permalink = api.publish(container_id)
    print(f"Paylaşıldı: {permalink or media_id}")
    dm_kurali_kur(media_id, rel, caption, cfg.user_id)

    posted.append({
        "file": rel,
        "media_id": media_id,
        "permalink": permalink,
        "posted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    save_posted(posted)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        sys.exit(f"HATA: {exc}")
