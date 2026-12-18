"""songkit: an MP3 to a song on an Alesis SR-18, as data you can upload with jtx-remote's custom firmware.

The steps (`sr18song STEP SONG.toml`, or `all`), each writing under the song's work folder:

  fetch   download the MP3 (or take yours with --mp3), check its sha256, split it with demucs
  grid    the record's tempo and bar grid, from the kick: straight fit, downbeat, bar count
  render  transcribe and cut: drums per bar, sampled hits for the BASS line, vocal phrases for PERC; simulate the
          SR-18 playing it (demo_<variant>.wav), and write the upload set (samples, manifest, keymaps, plan.json)
  qa      the render against the record: per bar, per 16th (level and pitch), voice timing, kick pattern
  slots   which factory sample slot each new sample overwrites, and how many flash sectors that rewrites

Everything song-specific is in the song file (songs/*.toml). The stock sounds a song uses (a kick) come from the
owner's own SR-18 sound-ROM dump, so nothing of the factory ROM ships with this.

Needs the `songkit` extra: numpy, scipy, librosa, soundfile, and demucs for `fetch`.
"""
