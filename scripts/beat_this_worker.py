r"""beat_this beat/downbeat worker — runs INSIDE the isolated `dad-beat` conda env
(torch + beat_this). Invoked as a subprocess by dadtool (3.12 librosa env):

    <miniforge>\envs\dad-beat\python.exe scripts\beat_this_worker.py "<audio path>"
    <miniforge>\envs\dad-beat\python.exe scripts\beat_this_worker.py --serve

Prints ONE line of JSON to stdout per track (all library chatter is routed to
stderr so stdout stays clean):
    {"beats": [<s>...], "downbeats": [<s>...], "bpm_median": <float>}
"""
import argparse
import contextlib
import json
import sys

for _s in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _track_file(f2b, np, path: str) -> dict:
    beats, downbeats = f2b(path)
    beats = [float(t) for t in beats]
    downbeats = [float(t) for t in downbeats]
    if len(beats) >= 3:
        ibi = np.diff(np.array(beats))
        ibi = ibi[(ibi > 0.15) & (ibi < 1.5)]
        bpm_median = float(60.0 / np.median(ibi)) if ibi.size else 0.0
    else:
        bpm_median = 0.0
    return {"beats": beats, "downbeats": downbeats, "bpm_median": bpm_median}


def main() -> None:
    ap = argparse.ArgumentParser(description="beat_this beat/downbeat worker.")
    ap.add_argument("audio", nargs="?", help="Single audio file path")
    ap.add_argument("--serve", action="store_true", help="Read JSONL jobs from stdin, write JSONL results to stdout")
    args = ap.parse_args()

    if not args.serve and not args.audio:
        sys.stderr.write("usage: beat_this_worker.py <audio> | --serve\n")
        sys.exit(2)

    import numpy as np

    f2b = None

    def _get_f2b():
        nonlocal f2b
        if f2b is None:
            from beat_this.inference import File2Beats

            f2b = File2Beats(checkpoint_path="final0", device="cpu", dbn=False)
        return f2b

    real_stdout = sys.stdout
    if not args.serve:
        with contextlib.redirect_stdout(sys.stderr):
            res = _track_file(_get_f2b(), np, args.audio)
        real_stdout.write(json.dumps(res))
        real_stdout.flush()
        return

    with contextlib.redirect_stdout(sys.stderr):
        while True:
            raw = sys.stdin.readline()
            if not raw:
                break
            s = raw.strip()
            if not s:
                continue
            jid = None
            try:
                job = json.loads(s)
                if isinstance(job, str):
                    audio_path = job
                else:
                    jid = job.get("id")
                    audio_path = job.get("audio") or job.get("path")
                if not audio_path:
                    raise ValueError("missing 'audio' path in job")
                out_obj = _track_file(_get_f2b(), np, str(audio_path))
            except Exception as ex:  # noqa: BLE001
                out_obj = {"error": str(ex)}
            if jid is not None:
                out_obj["id"] = jid
            real_stdout.write(json.dumps(out_obj) + "\n")
            real_stdout.flush()


if __name__ == "__main__":
    main()
