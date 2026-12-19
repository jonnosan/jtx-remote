"""sr18song: an MP3 to an SR-18 song, step by step (see jtxremote.songkit).

  sr18song fetch  SONG.toml [--mp3 PATH] [--device mps|cuda|cpu]
  sr18song grid   SONG.toml
  sr18song stock  SONG.toml --dump DIR        (your SR-18's sound-ROM dump: bank_NN.bin files)
  sr18song render SONG.toml [--variant NAME]
  sr18song qa     SONG.toml [--variant NAME]
  sr18song slots  SONG.toml --dump DIR [--variant NAME]
  sr18song build  SONG.toml --dump DIR [--variant NAME]   (restore.syx + keymaps_nor.tsv for jtx-remote sr18 install)
  sr18song all    SONG.toml --dump DIR [--mp3 PATH]

Files go under --work (default ./work)/<song file name>/.
"""
import argparse
import sys

from . import songfile

STEPS = ["fetch", "grid", "stock", "render", "qa", "slots", "build"]


def main(argv=None):
    p = argparse.ArgumentParser(prog="sr18song", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("step", choices=STEPS + ["all"])
    p.add_argument("song", help="the song file (songs/NAME.toml)")
    p.add_argument("--work", help="work root (default ./work)")
    p.add_argument("--mp3", help="your own copy of the song (checked against the song file's sha256)")
    p.add_argument("--dump", help="your SR-18 sound-ROM dump folder (bank_NN.bin)")
    p.add_argument("--device", help="demucs device (default: its own choice)")
    p.add_argument("--variant", action="append", help="only this variant (repeatable)")
    a = p.parse_args(argv)
    cfg = songfile.load(a.song)
    work = songfile.work_dir(cfg, a.work)
    work.mkdir(parents=True, exist_ok=True)
    steps = STEPS if a.step == "all" else [a.step]
    for step in steps:
        print(f"== {step}", file=sys.stderr)
        if step == "fetch":
            from . import fetch
            fetch.run(cfg, work, a.mp3, a.device)
        elif step == "grid":
            from . import grid
            grid.run(cfg, work, songfile.stems_dir(work))
        elif step == "stock":
            if not a.dump:
                p.error("stock needs --dump DIR")
            from . import stock
            stock.run(cfg, work, a.dump)
        elif step == "render":
            from . import render
            render.run(cfg, work, work / "stock", a.variant)
        elif step == "qa":
            from . import qa
            for v in a.variant or list(cfg["variants"]):
                print(f"-- {v}")
                qa.run(cfg, work, v)
        elif step == "slots":
            if not a.dump:
                p.error("slots needs --dump DIR")
            from . import slots
            for v in a.variant or list(cfg["variants"]):
                slots.run(cfg, work, a.dump, v)
        elif step == "build":
            if not a.dump:
                p.error("build needs --dump DIR")
            from . import build
            for v in a.variant or list(cfg["variants"]):
                build.run(cfg, work, a.dump, v)


if __name__ == "__main__":
    main()
