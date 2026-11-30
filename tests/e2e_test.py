"""End-to-end test: starts the MCP server over stdio as a real MCP client.

    python tests/e2e_test.py           # file / voicebank / utility tools (OpenUtau may be closed)
    python tests/e2e_test.py --live    # also drives the running OpenUtau through the bridge

The live part refuses to run if the open OpenUtau project has unsaved changes.
Set OPENUTAU_MCP_KEEP=1 to keep the temp folder.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile

from mcp import ClientSession
from mcp.client.stdio import stdio_client

from _server import server_params

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USTXCHECK = os.path.join(ROOT, ".build", "ustxcheck", "ustxcheck.exe")
passed: list[str] = []


def ok(cond, label, detail=None):
    if not cond:
        raise AssertionError(f"FAIL: {label}" + (f"\n  {detail}" if detail is not None else ""))
    passed.append(label)
    print(f"  ok  {label}", flush=True)


class Client:
    def __init__(self, session: ClientSession):
        self.s = session

    async def __call__(self, _tool, **args):
        name = _tool
        res = await self.s.call_tool(name, args)
        text = "".join(c.text for c in res.content if getattr(c, "text", None))
        if res.isError:
            raise RuntimeError(f"{name} failed: {text}")
        if res.structuredContent is not None and set(res.structuredContent) == {"result"}:
            return res.structuredContent["result"]
        texts = [c.text for c in res.content if getattr(c, "text", None) is not None]
        try:
            return [json.loads(t) for t in texts] if len(texts) > 1 else json.loads(text)
        except ValueError:
            return text

    async def error(self, name, **args) -> str:
        res = await self.s.call_tool(name, args)
        ok(res.isError, f"{name} returns an error")
        return "".join(c.text for c in res.content if getattr(c, "text", None))


async def file_tests(c: Client, tmp: str) -> dict:
    print("[utilities]")
    ok((await c("usage_guide")).startswith("# OpenUtau vocals"), "usage_guide returns the skill text without front matter")
    r = await c("split_lyrics", text="きゃりーぱみゅぱみゅ、ちゃっと")
    ok(r["lyrics"] == ["きゃ", "り", "+", "ぱ", "みゅ", "ぱ", "みゅ", "ちゃ", "っ", "と"], "Japanese mora split", r)
    r = await c("split_lyrics", text="夜空")
    ok(r["lyrics"] == ["よ", "ぞ", "ら"], "kanji -> hiragana", r)
    r = await c("split_lyrics", text="Hel-lo, beau-ti-ful world!")
    ok(r["lyrics"] == ["hello", "+", "beautiful", "+", "+", "world"], "English syllable split", r)
    err = await c.error("update_project")
    ok("/" in err and any("぀" <= ch <= "ヿ" for ch in err), "error message is bilingual", err)
    err = await c.error("playback", action="rewind")  # rejected by argument validation before the tool runs
    ok("rewind" in err and "引数が不正" in err, "argument validation errors are bilingual", err)
    ok("引数が不正" in await c.error("list_singers", source="cloud"), "a bad Literal value is bilingual")
    await c.error("list_singers", source="disk", refresh=True)
    await c.error("playback", action="stop", tick=0)
    await c.error("playback", action="seek", tick=0, track=1)
    await c.error("open_project", path="x.ustx", import_tempo=True)
    await c.error("open_project", path="x.ustx", import_tracks=True, force=True)
    await c.error("save_project", path="x.wav")
    ann = {t.name: t.annotations for t in (await c.s.list_tools()).tools}
    ok(all(ann[n].destructiveHint for n in ("update_project", "update_track", "update_part", "edit_notes", "set_lyrics",
                                             "set_note_expression", "set_pitch", "set_curve", "delete_notes",
                                             "save_project", "export_project", "convert_ust")),
       "tools that overwrite data are marked destructive")
    ok(all(ann[n].readOnlyHint for n in ("get_project", "list_notes", "list_singers", "get_singer", "split_lyrics")),
       "read tools are marked read-only")

    print("[voicebanks]")
    # Works with whatever voicebanks are installed: prefer a Japanese and an English one, else reuse any bank.
    # Only classic UTAU banks with samples: DiffSinger banks have no oto.ini and need other phonemizers.
    banks = [b for b in await c("list_singers", source="disk")
             if b.get("singer_type", "utau") == "utau" and (await c("get_singer", singer=b["id"]))["alias_count"]]
    ok(len(banks) > 0, "at least one classic UTAU voicebank installed (the tests need one)", banks)
    ja = next((b for b in banks if "JapanesePresamp" in (b.get("default_phonemizer") or "")), banks[0])
    en = next((b for b in banks if b is not ja and any(k in (b.get("name") or "") + (b.get("default_phonemizer") or "")
               for k in ("English", "Arpasing", "XSampa", "VCCV"))), ja)
    print(f"  using voicebanks: ja={ja['id']!r} en={en['id']!r}")
    r = (await c("get_singer", singer=ja["id"], alias_query="", limit=5))["aliases"]
    ok(r["total"] > 0 and len(r["results"]) == 5, "oto search lists aliases", r["total"])
    r = await c("get_singer", singer=en["name"])
    ok(r["alias_count"] > 0, "voicebank oto parsed", r["alias_count"])

    print("[file mode (path=)]")
    path = os.path.join(tmp, "song.ustx")
    s = await c("new_project", path=path, bpm=120, singer=ja["id"])
    ok(s["tracks"][0]["singer"] == ja["id"] and "JapanesePresamp" in s["tracks"][0]["phonemizer"], "create with singer")
    ok("overwrite" in await c.error("new_project", path=path), "new_project refuses to overwrite")
    await c.error("new_project", path=os.path.join(tmp, "x.txt"))
    ok((await c("add_part", path=path, track=0, position=0, duration=1920, name="JA"))["part"] == 0, "add part 0")
    r = await c("add_melody", path=path, part=0, lyrics="さくら さくら やよいの そらは",
                durations=[480, 480, 960], tones=["A4", "A4", "B4"])
    ok(r["lyrics"][:3] == ["さ", "く", "ら"] and len(r["added"]) == 13, "assign Japanese lyrics", r)
    t = await c("add_track", path=path, name="EN", singer=en["id"], phonemizer="EN X-SAMPA")
    ok(t["track"] == 1, "add English track")
    await c.error("add_track", path=path, renderer="CLASSIC")
    ok((await c("add_part", path=path, track=1, position=0, duration=1920, name="EN"))["part"] == 1, "add part 1")
    r = await c("add_melody", path=path, part=1, lyrics="Hel-lo world", tones="C4", start_tick=960)
    ok(r["lyrics"] == ["hello", "+", "world"], "assign English lyrics", r)
    r = await c("add_notes", path=path, part=1, notes=[{"position": 3840, "duration": 480, "tone": "E4", "lyric": "sing"}])
    ok(r["added"] == [3] and r["note_count"] == 4 and r["part_duration"] == 4320, "add notes grows the part", r)
    notes = (await c("list_notes", path=path, part=1))["notes"]
    ok([n["lyric"] for n in notes] == ["hello", "+", "world", "sing"] and notes[0]["tone"] == 60, "list notes", notes)
    await c("edit_notes", path=path, part=1, edits=[{"index": 3, "tone": "F4", "lyric": "song", "vibrato": {"length": 60}}])
    await c("edit_notes", path=path, part=0, edits=[{"index": 2, "vibrato": {"length": 50, "depth": 30}}])
    n1 = (await c("list_notes", path=path, part=1))["notes"][3]
    ok(n1["tone"] == 65 and n1["lyric"] == "song" and n1["vibrato"]["length"] == 60, "edit note + vibrato", n1)
    ok((await c("list_notes", path=path, part=0))["notes"][2]["vibrato"]["depth"] == 30, "vibrato on one note")
    await c("edit_notes", path=path, part=0, vibrato={"length": 70, "period": 190}, indices=[0, 1])
    v = [n["vibrato"] for n in (await c("list_notes", path=path, part=0))["notes"]]
    ok(v[0]["length"] == 70 and v[1]["period"] == 190 and v[2]["length"] == 50, "vibrato on listed notes", v[:3])
    await c("edit_notes", path=path, part=0, vibrato={"depth": 22})
    ok(all(n["vibrato"]["depth"] == 22 for n in (await c("list_notes", path=path, part=0))["notes"]), "vibrato on every note")
    await c.error("edit_notes", path=path, part=0)
    await c.error("edit_notes", path=path, part=0, edits=[{"index": 0, "lyric": "a"}], indices=[0])
    await c.error("delete_notes", path=path, part=1, indices=[])
    ok(len((await c("list_notes", path=path, part=1))["notes"]) == 4, "an empty indices list deletes nothing")
    await c.error("edit_notes", path=path, part=1, edits=[{"index": 0, "lyric": "x"}, {"index": 99, "lyric": "y"}])
    ok((await c("list_notes", path=path, part=1))["notes"][0]["lyric"] == "hello", "a bad index changes nothing")
    await c("delete_notes", path=path, part=1, indices=[3])
    ok(len((await c("list_notes", path=path, part=1))["notes"]) == 3, "delete note")
    r = await c("set_lyrics", path=path, part=1, text="Good-bye", start_index=0)
    ok(r["lyrics"] == ["goodbye", "+"] and r["changed"] == 2, "set lyrics from text", r)
    await c("set_lyrics", path=path, part=1, lyrics=["moon"], start_index=2)
    ok([n["lyric"] for n in (await c("list_notes", path=path, part=1))["notes"]] == ["goodbye", "+", "moon"], "set exact lyrics")
    await c.error("set_lyrics", path=path, part=1, lyrics=["a", "b"], start_index=2)
    await c("update_project", path=path, bpm=100)
    s = await c("update_project", path=path, bpm=140, tempo_tick=1920)
    ok([t["bpm"] for t in s["tempos"]] == [100, 140], "tempo + tempo change", s["tempos"])
    s = await c("update_project", path=path, remove_tempo=True, tempo_tick=1920, time_signature="3/4", key="F#")
    ok([t["bpm"] for t in s["tempos"]] == [100] and s["key"] == 6 and s["time_signatures"][0]["beat_per_bar"] == 3,
       "remove tempo, time signature, key", s)
    await c("update_project", path=path, time_signature="4/4")
    ok("1920" in await c.error("update_project", path=path, remove_tempo=True, tempo_tick=1920),
       "removing a missing tempo change fails like live")
    await c.error("new_project", path=os.path.join(tmp, "f.ustx"), force=True)
    t = await c("update_track", path=path, track=1, name="Lead", volume=-3, pan=10, mute=True)
    ok(t["name"] == "Lead" and t["volume"] == -3 and t["pan"] == 10 and t["mute"], "update track in a file", t)
    t = await c("update_track", path=path, track=1, volume=40, pan=-300)
    ok(t["volume"] == 12 and t["pan"] == -100, "file mode clamps volume and pan like live", t)
    t = await c("update_track", path=path, track=1, phonemizer="EN ARPA")
    ok(t["singer"] == en["id"] and t["phonemizer"].endswith("ArpasingPhonemizer"), "phonemizer alone keeps the singer", t)
    await c("update_track", path=path, track=1, phonemizer="EN X-SAMPA")
    part0 = (await c("get_project", path=path))["voice_parts"][0]
    ok(part0["duration"] >= 14 * 480, "part grew to fit notes", part0)
    mel = os.path.join(tmp, "melody.ustx")
    await c("new_project", path=mel, bpm=90)
    await c("add_part", path=mel, track=0, duration=7680)
    await c("add_melody", path=mel, part=0, melody="A4:1 A4:1 B4:2 r:1/2 C5:3/2", lyrics="さくらー")
    notes = (await c("list_notes", path=mel, part=0))["notes"]
    ok([(n["lyric"], n["tone"], n["position"], n["duration"]) for n in notes] ==
       [("さ", 69, 0, 480), ("く", 69, 480, 480), ("ら", 71, 960, 960), ("+", 72, 2160, 720)], "add melody with lyrics", notes)
    await c.error("add_melody", path=mel, part=0, melody="A4 B4", lyrics="あ")
    await c.error("add_melody", path=mel, part=0, melody="A4 B4", tones=60)
    ok((await c("update_part", path=mel, part=0, fit_to_notes=True))["duration"] == 3840, "fit part to the next bar line")
    p = await c("update_part", path=mel, part=0, name="Verse", position=1920)
    ok(p["name"] == "Verse" and p["position"] == 1920 and p["duration"] == 3840, "rename and move a part", p)

    print("[ust import/export]")
    await c("add_notes", path=path, part=0, notes=[{"position": 12480, "duration": 480, "tone": 69, "lyric": "ら"}])
    ust_path = os.path.join(tmp, "song.ust")
    await c("convert_ust", source=path, destination=ust_path, part=0)
    raw = open(ust_path, "rb").read().decode("shift_jis")
    ok("Lyric=さ" in raw and "Lyric=R" in raw and "Tempo=100" in raw, "UST export is Shift_JIS with rests")
    other = os.path.join(tmp, "song.bat")
    await c.error("convert_ust", source=path, destination=other, part=0)
    ok(not os.path.exists(other), "UST export only writes .ust files")
    ok("overwrite" in await c.error("convert_ust", source=path, destination=ust_path, part=0), "UST export refuses to overwrite")
    await c.error("convert_ust", source=path, destination=ust_path, overwrite=True, singer=ja["id"])
    await c("convert_ust", source=path, destination=ust_path, part=0, overwrite=True)
    back = os.path.join(tmp, "back.ustx")
    await c("convert_ust", source=ust_path, destination=back, singer=ja["id"])
    a = (await c("list_notes", path=path, part=0))["notes"]
    b = (await c("list_notes", path=back, part=0))["notes"]
    ok([(n["position"], n["duration"], n["tone"], n["lyric"]) for n in a] ==
       [(n["position"], n["duration"], n["tone"], n["lyric"]) for n in b], "UST round trip keeps notes")
    utf = os.path.join(tmp, "utf8.ust")
    with open(utf, "w", encoding="utf-8") as f:
        f.write("[#VERSION]\nUST Version1.2\nCharset=UTF-8\n[#SETTING]\nTempo=90\n[#0000]\nLength=480\nLyric=R\nNoteNum=60\n"
                "[#0001]\nLength=960\nLyric=うた\nNoteNum=62\n[#TRACKEND]\n")
    s = await c("convert_ust", source=utf, destination=os.path.join(tmp, "utf8.ustx"))
    n = (await c("list_notes", path=os.path.join(tmp, "utf8.ustx"), part=0))["notes"]
    ok(s["tempos"][0]["bpm"] == 90 and n == [{**n[0], "position": 480, "duration": 960, "tone": 62, "lyric": "うた"}],
       "UST import honours Charset= and skips rests", n)
    tuned = os.path.join(tmp, "tuned.ust")
    with open(tuned, "w", encoding="utf-8") as f:
        f.write("[#VERSION]\nUST Version1.2\nCharset=UTF-8\n[#SETTING]\nTempo=120\n"
                "[#0000]\nLength=480\nLyric=a\nNoteNum=60\n"
                "[#0001]\nLength=960\nLyric=i\nNoteNum=62\nPBS=-50;-20\nPBW=60,100\nPBY=5,\nPBM=,s,r\n"
                "VBR=65,180,35,20,30,0,0,0\n[#0002]\nLength=480\nLyric=R\nNoteNum=60\n"
                "[#0003]\nLength=480\nLyric=u\nNoteNum=64\nPBS=-30\n[#TRACKEND]\n")
    tx = os.path.join(tmp, "tuned.ustx")
    await c("convert_ust", source=tuned, destination=tx)
    n = (await c("list_notes", path=tx, part=0))["notes"]
    pts = [(p["x"], p["y"], p["shape"]) for p in n[1]["pitch"]["points"]]
    ok(pts == [(-50, -20, "io"), (10, 5, "l"), (110, 0, "o")], "UST import keeps PBS/PBW/PBY/PBM", pts)
    ok(n[1]["vibrato"] == {"length": 65, "period": 180, "depth": 35, "in": 20, "out": 30, "shift": 0, "drift": 0},
       "UST import keeps VBR", n[1]["vibrato"])
    ok([(p["x"], p["y"]) for p in n[2]["pitch"]["points"]] == [(-30, 0), (40, 0)] and n[0]["vibrato"]["length"] == 0,
       "PBS alone moves the first point; no VBR = no vibrato", n[2])
    ok([x["pitch"]["snap_first"] for x in n] == [False, True, False], "snap_first off after a rest", n)
    if os.path.isfile(USTXCHECK):  # OpenUtau's own UST importer must give the same notes, pitch points and vibrato
        seen = [[ln for ln in subprocess.run([USTXCHECK, f], capture_output=True, text=True, encoding="utf-8")
                 .stdout.splitlines() if ln.startswith("    ")] for f in (tuned, tx)]
        ok(seen[0] and seen[0] == seen[1], "UST import matches OpenUtau's importer", seen)
    tuned2 = os.path.join(tmp, "tuned2.ust")
    await c("convert_ust", source=tx, destination=tuned2, encoding="utf-8")
    raw = open(tuned2, encoding="utf-8").read()
    ok("PBS=-50;-20" in raw and "PBW=60,100" in raw and "PBM=,s,r" in raw and "VBR=65,180,35,20,30,0,0" in raw,
       "UST export writes PBS/PBW/PBY/PBM and VBR", raw)
    await c("convert_ust", source=tuned2, destination=os.path.join(tmp, "tuned2.ustx"))
    n2 = (await c("list_notes", path=os.path.join(tmp, "tuned2.ustx"), part=0))["notes"]
    ok([(x["pitch"], x["vibrato"]) for x in n2] == [(x["pitch"], x["vibrato"]) for x in n], "UST tuning round trip", n2)
    await c("edit_notes", path=tx, part=0, edits=[{"index": 1, "phoneme_overrides": [
        {"index": 0, "offset": -30, "preutter_delta": 12.5}, {"index": 1, "overlap_delta": 5}]}])
    ov = (await c("list_notes", path=tx, part=0))["notes"][1]["phoneme_overrides"]
    ok(ov == [{"index": 0, "offset": -30, "preutter_delta": 12.5}, {"index": 1, "overlap_delta": 5.0}],
       "edit phoneme overrides", ov)
    await c("edit_notes", path=tx, part=0, edits=[{"index": 1, "phoneme_overrides": [
        {"index": 0, "offset": 0, "preutter_delta": 0}]}])
    ov = (await c("list_notes", path=tx, part=0))["notes"][1]["phoneme_overrides"]
    ok(ov == [{"index": 1, "overlap_delta": 5.0}], "0 clears a phoneme override", ov)

    if os.path.isfile(USTXCHECK):
        out = subprocess.run([USTXCHECK, path, back, tx], capture_output=True, text=True, encoding="utf-8")
        ok(out.returncode == 0, "OpenUtau.Core loads the written .ustx files", out.stdout + out.stderr)
    else:
        print("  skip  OpenUtau.Core loader check (build tools/ustxcheck to enable)")
    return {"path": path, "ja": ja, "en": en}


async def live_tests(c: Client, tmp: str, ctx: dict):
    print("[live: bridge]")
    st = await c("openutau_status")
    ok(st["bridge"], "bridge reachable", st.get("hint"))
    if not st["project"]["saved"]:
        raise SystemExit("OpenUtau has unsaved changes; save or close that project before running --live")
    phs = await c("list_phonemizers")
    types = [p["type"] for p in phs]
    ok("OpenUtau.Plugin.Builtin.JapanesePresampPhonemizer" in types and "OpenUtau.Plugin.Builtin.EnXSampaPhonemizer" in types,
       "phonemizers listed")
    ok(not any("OpenUtauMcp" in t for t in types), "bridge carrier is not in the phonemizer list")
    singers = await c("list_singers")
    ok({ctx["ja"]["id"], ctx["en"]["id"]} <= {s["id"] for s in singers}, "voicebank ids match OpenUtau singer ids")
    r = await c("rank_phonemizers", singer=ctx["ja"]["id"], language="JA")
    ok(r["best"] and r["ranking"][0]["score"] > 0 and " to " not in r["best_tag"], "rank_phonemizers picks a native phonemizer",
       r["ranking"][:3])
    err = await c.error("update_track", track=0, phonemizer="EN CVVC")
    ok("Installed EN phonemizers" in err, "unknown phonemizer lists same-language ones", err)

    print("[live: project]")
    p = await c("open_project", path=ctx["path"])
    ok(len(p["tracks"]) == 2 and all(t["singer_found"] for t in p["tracks"]), "open file-created project", p["tracks"])
    ok(p["tracks"][1]["phonemizer"].endswith("EnXSampaPhonemizer"), "English track phonemizer kept")
    ok(len(p["voice_parts"]) == 2 and p["voice_parts"][0]["note_count"] == 14, "parts and notes loaded", p["voice_parts"])

    print("[live: notes]")
    before = (await c("list_notes", part=0))["notes"]
    r = await c("edit_notes", part=0, edits=[{"index": 0, "tone": "C5", "duration": 240}, {"index": 1, "position": 240}])
    ok(r["notes"][0]["tone"] == 72 and r["notes"][0]["duration"] == 240 and r["notes"][1]["position"] == 240, "edit notes in place")
    await c("undo_redo")
    ok((await c("list_notes", part=0))["notes"][:2] == before[:2], "undo restores the edit (one undo step)")
    await c("undo_redo", action="redo")
    ok((await c("list_notes", part=0))["notes"][0]["tone"] == 72, "redo")

    r = await c("set_lyrics", part=0, text="ゆうやけ こやけで", start_index=0)
    notes = (await c("list_notes", part=0))["notes"]
    ok([n["lyric"] for n in notes[:7]] == ["ゆ", "う", "や", "け", "こ", "や", "け"], "Japanese lyrics on existing notes", r)
    r = await c("add_melody", part=1, lyrics="Twin-kle lit-tle star", start_tick=1920, durations=[240, 240, 480], tones=["G4", "G4", "D5"])
    ok(r["lyrics"] == ["twinkle", "+", "little", "+", "star"] and len(r["added"]) == 5, "English lyrics as new notes", r)

    print("[live: phonemes]")
    ph = await c("list_phonemes", part=0)
    # Whether each phoneme has a sample depends on the installed voicebank, so that is reported, not asserted.
    for part in (0, 1):
        ph = await c("list_phonemes", part=part)
        ok(ph["phonemes"] and all("has_oto" in x for x in ph["phonemes"]), f"phonemes listed for part {part}")
        print(f"  part {part}: {sum(x['has_oto'] for x in ph['phonemes'])}/{len(ph['phonemes'])} phonemes have samples")
    await c("edit_notes", part=0, edits=[{"index": 1, "phoneme_overrides": [{"index": 0, "offset": -20}]}])
    ov = (await c("list_notes", part=0))["notes"][1]["phoneme_overrides"]
    ok(ov and ov[0]["index"] == 0 and ov[0]["offset"] == -20, "phoneme offset override", ov)
    await c("undo_redo")

    print("[live: expression + undo]")
    await c("set_note_expression", part=0, abbr="vel", value=150, indices=[0, 1])
    exps = [n["expressions"] for n in (await c("list_notes", part=0))["notes"][:3]]
    ok(any(e["abbr"] == "vel" and e["value"] == 150 for e in exps[0]) and not any(e["abbr"] == "vel" for e in exps[2]),
       "velocity set on chosen notes", exps)
    await c("undo_redo")
    exps = [n["expressions"] for n in (await c("list_notes", part=0))["notes"][:2]]
    ok(not any(e["abbr"] == "vel" for es in exps for e in es), "undo removes the expression", exps)
    await c.error("set_note_expression", part=0, abbr="dyn", value=1)

    print("[live: pitch + curves]")
    await c("set_pitch", part=0, indices=[2], points=[{"x": -40, "y": -20}, {"x": 60, "y": 0}, {"x": 300, "y": -30, "shape": "i"}],
            snap_first=False)
    pitch = (await c("list_notes", part=0))["notes"][2]["pitch"]
    ok([(p["x"], p["y"]) for p in pitch["points"]] == [(-40, -20), (60, 0), (300, -30)] and pitch["points"][2]["shape"] == "i",
       "pitch points replaced", pitch)
    await c("set_curve", part=0, abbr="dyn", points=[[0, 0], [960, -60], [1920, 0]])
    cur = await c("get_curve", part=0, abbr="dyn")
    ok(any(x == 960 and y == -60 for x, y in cur["points"]), "dynamics curve drawn", cur["points"][:8])
    await c("set_curve", part=0, abbr="dyn")
    ok(all(y == 0 for _, y in (await c("get_curve", part=0, abbr="dyn"))["points"]), "curve cleared")
    await c.error("set_curve", part=0, abbr="vel", points=[[0, 1]])
    ok(any(s["id"] == ctx["ja"]["id"] for s in await c("list_singers", refresh=True)), "refresh singers keeps installed banks")

    print("[live: tempo / key / tracks]")
    p = await c("update_project", bpm=150)
    ok(p["tempos"][0]["bpm"] == 150, "tempo set live")
    p = await c("update_project", key="D")
    ok(p["key"] == 2, "key set")
    p = await c("add_track", singer=ctx["ja"]["name"], name="Harmony")
    t = p["summary"]["tracks"][p["track"]]
    ok(t["singer_id"] == ctx["ja"]["id"] and t["phonemizer"].endswith("JapanesePresampPhonemizer") and t["renderer"],
       "add track applies singer default phonemizer + renderer", t)
    await c("update_track", track=p["track"], volume=-6, pan=20, mute=True)
    t = (await c("get_project"))["tracks"][p["track"]]
    ok(t["volume"] == -6 and t["pan"] == 20 and t["mute"], "update track mixer", t)
    await c("remove_track", track=p["track"])
    ok(len((await c("get_project"))["tracks"]) == 2, "remove track")

    print("[live: playback]")
    r = await c("playback", action="play", tick=0, end_tick=480)
    await c("playback", action="stop")
    ok(isinstance(r, dict) and "playing" in r, "play / stop")
    ok((await c("playback", action="seek", tick=960))["position"] == 960, "seek")

    print("[live: export + save]")
    wav = os.path.join(tmp, "mix.wav")
    r = await c("export_project", path=wav)
    size = os.path.getsize(wav) if os.path.exists(wav) else 0
    ok(size > 200_000, f"mixdown WAV rendered ({size} bytes)", r)
    r = await c("export_project", path=os.path.join(tmp, "tracks", "t.wav"), per_track=True)
    ok(len(r["files"]) == 2 and all(f["bytes"] > 50_000 for f in r["files"]), "per-track WAVs", r)
    mid = os.path.join(tmp, "song.mid")
    ok((await c("export_project", path=mid))["bytes"] > 0, "MIDI export")
    saved = os.path.join(tmp, "saved.ustx")
    p = await c("save_project", path=saved)
    ok(p["saved"] and os.path.isfile(saved), "save project")
    s = await c("get_project", path=saved)
    ok(s["tempos"][0]["bpm"] == 150 and s["voice_parts"][1]["note_count"] == 8, "file tools read OpenUtau's saved file", s)


def unit_tests():
    print("[guide and launch helpers]")
    sys.path.insert(0, os.path.join(ROOT, "src"))
    from openutau_mcp import app, music
    from openutau_mcp.server import FRONT_MATTER
    for name, midi in {"C4": 60, "Cb4": 59, "C-1": 0, "Bb3": 58, "A#3": 58, 61: 61, "61": 61}.items():
        ok(music.to_midi(name) == midi, f"{name} = MIDI {midi}")
    ok(music.beats_to_ticks(1.5) == 720, "1.5 beats = 720 ticks")
    for src, want in {"---\nname: x\n---\n# T\n\n---\n\n## N\n": "# T\n\n---\n\n## N\n",
                      "---\n---\n# T\nintro\n\n---\n\n## N\n": "# T\nintro\n\n---\n\n## N\n",
                      "---\nname: x\n---": "", "# T\n---\n": "# T\n---\n"}.items():
        ok(FRONT_MATTER.sub("", src, count=1) == want, "front matter stripped, later --- rules kept", src)
    saved = {k: v for k, v in os.environ.items() if k.upper().startswith("OPENUTAU")}
    try:
        for k in saved:
            del os.environ[k]
        ok(app.cmd_env("OPENUTAU") == ({}, []), "no OPENUTAU_* settings: no cmd wrapper")
        os.environ.update(OPENUTAU_MCP_PORT="52000", OPENUTAU_DATA_DIR="C:\\100%\\x")
        extra, warnings = app.cmd_env("OPENUTAU")
        ok(extra == {"OPENUTAU_MCP_PORT": "52000"} and len(warnings) == 1, "a value with % is left out with a warning",
           (extra, warnings))
    finally:
        for k in [k for k in os.environ if k.upper().startswith("OPENUTAU")]:
            del os.environ[k]
        os.environ.update(saved)


async def main():
    live = "--live" in sys.argv
    unit_tests()
    tmp = tempfile.mkdtemp(prefix="openutau-mcp-e2e-")
    params = server_params()
    try:
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                init = await session.initialize()
                ok("openutau_status" in (init.instructions or ""), "server instructions present")
                c = Client(session)
                ctx = await file_tests(c, tmp)
                if live:
                    await live_tests(c, tmp, ctx)
        print(f"\nPASSED {len(passed)} checks ({'file + live' if live else 'file'})")
    finally:
        if os.environ.get("OPENUTAU_MCP_KEEP"):
            print(f"kept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
