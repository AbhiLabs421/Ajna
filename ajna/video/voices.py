"""Speech from the voices the computer already has. Nothing is downloaded.

Windows gives the moment each word starts, which moves the lips and the
subtitles. macOS (`say`) and Linux (`espeak-ng`) give only sound, so there
the word times are worked out from the length of the words.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

_WINDOWS = r"""
param([string]$job)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.SpeechSynthesis.SpeechSynthesizer,Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime]
[void][Windows.Media.SpeechSynthesis.SpeechSynthesisStream,Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime]
$all = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices
if (-not $job) {
  $out = @($all | ForEach-Object { @{ name = $_.DisplayName; lang = $_.Language; sex = "$($_.Gender)" } })
  ConvertTo-Json -Compress -InputObject $out
  exit
}
$wait = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and
  $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$wait = $wait.MakeGenericMethod([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
$items = [IO.File]::ReadAllText($job) | ConvertFrom-Json
$done = @()
foreach ($item in $items) {
  $s = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
  $s.Voice = $all | Where-Object { $_.DisplayName -eq $item.voice } | Select-Object -First 1
  try { $s.Options.IncludeWordBoundaryMetadata = $true; $s.Options.SpeakingRate = $item.speed } catch { }
  $task = $wait.Invoke($null, @($s.SynthesizeTextToStreamAsync($item.text)))
  $task.Wait()
  $from = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($task.Result)
  $to = [IO.File]::Create($item.out); $from.CopyTo($to); $to.Close()
  $cues = @()
  foreach ($track in $task.Result.TimedMetadataTracks) {
    foreach ($c in $track.Cues) { $cues += [math]::Round($c.StartTime.TotalSeconds, 3); $cues += $c.StartPositionInInput }
  }
  $done += ,@{ cues = $cues }
}
ConvertTo-Json -Compress -Depth 4 -InputObject $done
"""


class VoiceError(ValueError):
    pass


def _run(command, seconds=120):
    done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=seconds, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise VoiceError("the computer's speech failed: %s"
                         % done.stderr.decode("utf-8", "replace").strip()[:300])
    return done.stdout.decode("utf-8", "replace")


def _powershell(folder, *args):
    script = os.path.join(folder, "speak.ps1")
    with open(script, "w", encoding="utf-8-sig") as fh:
        fh.write(_WINDOWS)
    # Windows' own PowerShell: the newer one cannot load these classes.
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                       "powershell.exe")
    text = _run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script] + list(args))
    return json.loads(text.strip() or "[]")


def available():
    """[{name, lang, sex}] for this machine; [] when it has no speech."""
    try:
        if sys.platform == "win32":
            folder = tempfile.mkdtemp(prefix="ajna-voice-")
            try:
                return _powershell(folder)
            finally:
                shutil.rmtree(folder, True)
        if sys.platform == "darwin":
            found = re.findall(r"^(.+?)\s+([a-z]{2,3}[_-]\w+)\s+#", _run(["say", "-v", "?"], 20), re.M)
            return [{"name": n, "lang": code.replace("_", "-"), "sex": ""} for n, code in found]
        if shutil.which("espeak-ng"):
            rows = [line.split() for line in _run(["espeak-ng", "--voices"], 20).splitlines()[1:]]
            return [{"name": r[1], "lang": r[1], "sex": {"M": "Male", "F": "Female"}.get(r[2][-1], "")}
                    for r in rows if len(r) > 3]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return []


# A script that cannot be read by an English voice, and the languages that can.
_SCRIPTS = (("\u0900", "\u097f", ("hi", "mr", "ne", "sa"), "Hindi"), ("\u0980", "\u09ff", ("bn", "as"), "Bengali"),
            ("\u0a80", "\u0aff", ("gu",), "Gujarati"), ("\u0a00", "\u0a7f", ("pa",), "Punjabi"),
            ("\u0b80", "\u0bff", ("ta",), "Tamil"), ("\u0c00", "\u0c7f", ("te",), "Telugu"),
            ("\u0c80", "\u0cff", ("kn",), "Kannada"), ("\u0d00", "\u0d7f", ("ml",), "Malayalam"),
            ("\u0600", "\u06ff", ("ar", "ur", "fa"), "Arabic or Urdu"), ("\u0400", "\u04ff", ("ru", "uk", "bg", "sr"), "Cyrillic"),
            ("\u3040", "\u30ff", ("ja",), "Japanese"), ("\uac00", "\ud7af", ("ko",), "Korean"),
            ("\u4e00", "\u9fff", ("zh", "ja", "cmn"), "Chinese"))


def choose(voices, text, wanted="", likes=(), sex=""):
    """The voice to read `text`: the one asked for, or one that suits the presenter."""
    if wanted:
        for test in (lambda v: v["name"].lower() == wanted.lower(), lambda v: wanted.lower() in v["name"].lower()):
            for voice in voices:
                if test(voice):
                    return voice["name"]
        raise VoiceError("this computer has no voice called %r. It has: %s" % (
            wanted, ", ".join(v["name"] for v in voices[:20]) or "none"))
    langs, name = ("en",), "English"
    for low, high, codes, label in _SCRIPTS:
        if any(low <= ch <= high for ch in text):
            langs, name = codes, label
            break
    fit = [v for v in voices if v["lang"].lower().split("-")[0] in langs]
    if not fit:
        if langs == ("en",) and voices:
            return voices[0]["name"]
        raise VoiceError("this computer has no voice that can read %s. Add one (on Windows: Settings, Time & "
                         "language, Speech, Add voices), or write it in Latin letters, or set \"voice\": \"none\" "
                         "for subtitles only" % name)
    for like in likes:
        for voice in fit:
            if like.lower() in voice["name"].lower():
                return voice["name"]
    same = [v for v in fit if v["sex"].lower() == sex] if sex else []
    return (same or fit)[0]["name"]


def speak(lines, folder):
    """Say each {text, voice, speed}. Returns [(sound file, [(second, character)] or None)]."""
    jobs = [dict(line, out=os.path.join(folder, "say%d.wav" % n)) for n, line in enumerate(lines)]
    if not jobs:
        return []
    if sys.platform == "win32":
        path = os.path.join(folder, "say.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(jobs, fh)
        told = _powershell(folder, "-job", path)
        cues = [list(zip(t["cues"][::2], t["cues"][1::2])) or None for t in told]
    else:
        cues = [None] * len(jobs)
        for job in jobs:
            text = os.path.join(folder, "say.txt")     # from a file: text can never be read as an option
            with open(text, "w", encoding="utf-8") as fh:
                fh.write(job["text"])
            if sys.platform == "darwin":
                _run(["say", "-v", job["voice"], "-r", str(int(175 * job["speed"])), "-f", text, "-o", job["out"],
                      "--file-format=WAVE", "--data-format=LEI16@22050"])
            else:
                _run(["espeak-ng", "-v", job["voice"], "-s", str(int(160 * job["speed"])), "-f", text,
                      "-w", job["out"]])
    for job in jobs:
        if not os.path.exists(job["out"]) or os.path.getsize(job["out"]) < 100:
            raise VoiceError("the voice %s made no sound" % job["voice"])
    return [(job["out"], cue) for job, cue in zip(jobs, cues)]


def words(text, cues):
    """[[start or None, word]] for the words of `text`, from (second, character) cues."""
    out, cues = [], sorted(cues or [], key=lambda c: c[1])
    for m in re.finditer(r"\S+", text):
        inside = [t for t, at in cues if m.start() <= at < m.end()]
        out.append([min(inside) if inside else None, m.group()])
    return out
