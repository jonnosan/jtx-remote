"""Step `fetch`: the song's MP3 into WORK/origin/ (downloaded, or your own copy), its sha256 checked, then split
into drums / bass / other / vocals with demucs (WORK/stems/<model>/<name>/)."""
import pathlib
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request

from . import songfile


def get_mp3(cfg, work: pathlib.Path, mp3=None) -> pathlib.Path:
    origin = work / "origin"
    origin.mkdir(parents=True, exist_ok=True)
    have = sorted(origin.glob("*.mp3"))
    if mp3:
        dst = origin / pathlib.Path(mp3).name
        if pathlib.Path(mp3).resolve() != dst.resolve():
            shutil.copyfile(mp3, dst)
    elif have:
        dst = have[0]
    elif cfg["source"]["url"]:
        url = cfg["source"]["url"]
        dst = origin / urllib.parse.unquote(url.rsplit("/", 1)[-1])
        req = urllib.request.Request(url, headers={"User-Agent": "jtx-remote-songkit"})
        with urllib.request.urlopen(req, timeout=120) as r, open(dst, "wb") as f:
            shutil.copyfileobj(r, f)
    else:
        raise SystemExit("this song file has no url: pass your own copy with --mp3 PATH")
    want = cfg["source"]["sha256"]
    got = songfile.sha256(dst)
    if want and got != want:
        raise SystemExit(f"{dst.name}: sha256 {got} is not the song file's {want} (a different master or edit;"
                         " the timings in the song file would not fit)")
    return dst


def split(cfg, work: pathlib.Path, mp3: pathlib.Path, device=None) -> pathlib.Path:
    model = cfg["demucs"]["model"]
    out = work / "stems" / model / mp3.stem
    if (out / "vocals.wav").exists():
        return out
    cmd = [sys.executable, "-m", "demucs", "-n", model, "-o", str(work / "stems"), str(mp3)]
    if device:
        cmd[3:3] = ["-d", device]
    subprocess.run(cmd, check=True)
    return out


def run(cfg, work, mp3=None, device=None):
    src = get_mp3(cfg, work, mp3)
    out = split(cfg, work, src, device)
    print(f"{src.name}: sha256 ok; stems in {out}")
