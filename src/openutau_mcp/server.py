"""OpenUtau MCP server (stdio). Every tool description and error is English, then Japanese."""

import functools
import os
import re
from typing import Annotated, Any, Literal

import pydantic_core
from mcp.types import ToolAnnotations
from .schema import FastMCP
from pydantic import BaseModel, Field

from . import __version__, app, bridge, music, ust, ustx, voicebanks
from . import lyrics as lyric_text
from .errors import OpenUtauError

INSTRUCTIONS = """\
Control OpenUtau (singing synthesis) in English or Japanese.
1. Call openutau_status first. Live tools need OpenUtau running with the OpenUtauMcp plugin (the "bridge").
   If it is not running, call launch_openutau. Tools with a `path` parameter edit that .ustx file directly when
   it is given (OpenUtau may be closed); without it they edit the project open in OpenUtau. list_singers
   (source="disk"), get_singer, convert_ust and split_lyrics also work with OpenUtau closed.
2. Time is in ticks: 480 ticks = one quarter note (1920 = one 4/4 bar). Note positions are relative to their part.
3. Pitch: MIDI number or name. C4 = 60 (middle C), A4 = 69, C#4/Db4 = 61, C-1 = 0.
4. Indexes: "track" = track number; "part" = index among voice parts only; "note" = index in the part, sorted by position.
5. Lyrics (add_melody / set_lyrics): Japanese = one mora per note (きゃ is one note; っ is its own note;
   ー becomes a "+" note that holds the previous vowel; punctuation is dropped; kanji become hiragana when pykakasi is installed). English = one word per
   note; write hyphens for syllables ("hel-lo") and the extra syllables become "+" extender notes.
6. Phonemizer by voicebank: Japanese UTAU bank -> OpenUtau.Plugin.Builtin.JapanesePresampPhonemizer ("JA VCV & CVVC");
   English ARPAsing bank -> ArpasingPhonemizer ("EN ARPA"); English VCCV bank -> EnglishVCCVPhonemizer ("EN VCCV");
   English X-SAMPA bank -> EnXSampaPhonemizer ("EN X-SAMPA");
   English lyrics on a Japanese bank -> ENtoJAPhonemizer ("EN to JA"). Check list_phonemes: has_oto=false means the
   voicebank has no sample for that phoneme.
7. Each live edit is one undo step (undo_redo). Save with save_project.
8. Before a song task, call usage_guide once for the full workflow and quality rules (skip it if the openutau skill is loaded).

OpenUtau（歌声合成）を英語・日本語で操作します。
1. まず openutau_status を呼んでください。ライブ操作には OpenUtauMcp プラグイン（ブリッジ）入りの OpenUtau が必要です。
   起動していなければ launch_openutau。`path` を取るツールは、指定するとその .ustx ファイルを直接編集し（OpenUtau は閉じたままで可）、
   省略すると OpenUtau で開いているプロジェクトを編集します。list_singers（source="disk"）、get_singer、convert_ust、
   split_lyrics も OpenUtau なしで使えます。
2. 時間はティック単位：四分音符 = 480（4/4 の1小節 = 1920）。音符の位置はパートの先頭からの相対値です。
3. 音高は MIDI 番号か音名：C4 = 60（中央ド）、A4 = 69、C#4/Db4 = 61、C-1 = 0。
4. 番号：track はトラック番号、part はボイスパートだけを数えた番号、note はパート内の位置順の番号です。
5. 歌詞（add_melody / set_lyrics）：日本語は1音符1モーラ（「きゃ」で1音符、「っ」は単独の音符、「ー」は前の母音を伸ばす「+」音符、句読点は除去、pykakasi があれば漢字をひらがなに）。
   英語は1音符1単語。音節はハイフンで区切ると（hel-lo）、残りの音節が「+」の延長音符になります。
6. 音源に合う音素化器：日本語 UTAU 音源 → JapanesePresampPhonemizer、英語 ARPAsing → ArpasingPhonemizer、
   英語 VCCV → EnglishVCCVPhonemizer、英語 X-SAMPA→ EnXSampaPhonemizer、
   日本語音源で英語歌詞 → ENtoJAPhonemizer。list_phonemes の has_oto=false は音源に該当サンプルがないことを示します。
7. ライブ編集は1回の呼び出しが1回の取り消し単位です（undo_redo）。保存は save_project。
8. 曲作りの前に usage_guide を一度呼び、手順と品質ルールの全文を読んでください（openutau スキルを読み込み済みなら不要）。
"""

mcp = FastMCP("openutau", instructions=INSTRUCTIONS, log_level="WARNING")
mcp._mcp_server.version = __version__  # FastMCP would report the MCP SDK's version


def _tool(title: str, read_only: bool = False, destructive: bool = False, idempotent: bool = False):
    """mcp.tool() with MCP annotations that turns unexpected exceptions into bilingual errors."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                r = fn(*args, **kwargs)
                # one JSON text block: FastMCP would send a list as one block per item (none when empty)
                return pydantic_core.to_json(r, fallback=str, indent=2).decode() if isinstance(r, list) else r
            except OpenUtauError:
                raise
            except Exception as e:  # noqa: BLE001 - surface anything else in both languages
                raise OpenUtauError(f"{type(e).__name__}: {e}", f"予期しないエラー {type(e).__name__}: {e}") from e
        hints = ToolAnnotations(title=title, readOnlyHint=read_only, destructiveHint=destructive,
                                idempotentHint=idempotent, openWorldHint=False)
        return mcp.tool(title=title, annotations=hints, structured_output=False)(wrapper)
    return deco


Pitch = int | str
_PITCH_DESC = "MIDI number or note name (C4 = 60, A#3, Bb3). / MIDI 番号または音名（C4 = 60）"

# Shared parameter types: one description each, so every tool explains its arguments the same way.
FilePath = Annotated[str | None, Field(
    description="A .ustx file to edit directly (OpenUtau may be closed). Omit to use the project open in OpenUtau "
                "(needs the bridge). / 直接編集する .ustx ファイル（OpenUtau は閉じていて可）。省略で OpenUtau のプロジェクト")]
Part = Annotated[int, Field(
    description="Voice part index from 0, counting voice parts only (see get_project voice_parts). "
                "/ ボイスパート番号（0 から、ボイスパートのみ数える）")]
Track = Annotated[int, Field(description="Track index from 0 (see get_project tracks). / トラック番号（0 から）")]
Force = Annotated[bool, Field(
    description="true discards unsaved changes in OpenUtau; false (default) refuses instead. / true で未保存の変更を破棄")]
Language = Annotated[str, Field(
    description='Lyric language: "auto" (default, detected), "ja" or "en". / 歌詞の言語（auto / ja / en）')]
Singer = Annotated[str | None, Field(
    description="Voicebank id or name as list_singers returns it. / 音源の ID か名前（list_singers の値）")]
Phonemizer = Annotated[str | None, Field(
    description='Phonemizer as full type name, class name or tag, e.g. "EN ARPA", "JA VCV & CVVC". Omit for the '
                "voicebank default. / 音素化器（型名・クラス名・タグ）。省略で音源の既定")]
Indices = Annotated[list[int] | None, Field(
    description="Note indexes in the part (see list_notes). Omit for every note. / 音符番号のリスト。省略で全音符")]
Abbr = Annotated[str, Field(description='Expression abbreviation, e.g. "dyn", "vel", "tenc". / 表情の略称')]


class NoteIn(BaseModel):
    position: int = Field(description="Start tick, relative to the part. / パート先頭からの開始ティック")
    duration: int = Field(description="Length in ticks (480 = quarter note). / 長さ（ティック、480 = 四分音符）")
    tone: Pitch = Field(description=_PITCH_DESC)
    lyric: str = Field("a", description="Lyric, one syllable or mora; '+' extends the previous one. / 歌詞")


class Vibrato(BaseModel):
    length: float | None = Field(None, description="Percent of note length 0..100 (0 = off). / 音符長に対する割合（0 で無効）")
    period: float | None = Field(None, description="Period in ms 5..500. / 周期（ミリ秒）")
    depth: float | None = Field(None, description="Depth in cents 5..200. / 深さ（セント）")
    in_: float | None = Field(None, alias="in", description="Fade-in percent 0..100. / フェードイン（%）")
    out: float | None = Field(None, description="Fade-out percent 0..100. / フェードアウト（%）")
    shift: float | None = Field(None, description="Phase shift percent 0..100. / 位相シフト（%）")
    drift: float | None = Field(None, description="Pitch drift (-100..100). / ドリフト（-100〜100）")

    def values(self) -> dict:
        return {k: v for k, v in {"length": self.length, "period": self.period, "depth": self.depth, "in": self.in_,
                                  "out": self.out, "shift": self.shift, "drift": self.drift}.items() if v is not None}


class PhonemeOverride(BaseModel):
    index: int = Field(description="Phoneme index within the note (0 = first; see list_phonemes). / 音符内の音素番号")
    offset: int | None = Field(None, description="Move the phoneme start by ticks (- = earlier; 0 clears). / 音素の開始をティックでずらす（負で早く、0 で解除）")
    preutter_delta: float | None = Field(None, description="Preutterance change in ms (0 clears). / 先行発声の増減（ミリ秒、0 で解除）")
    overlap_delta: float | None = Field(None, description="Overlap change in ms (0 clears). / オーバーラップの増減（ミリ秒、0 で解除）")


class NoteEdit(BaseModel):
    index: int = Field(description="Note index in the part. / パート内の音符番号")
    position: int | None = Field(None, description="New start tick. / 新しい開始ティック")
    duration: int | None = Field(None, description="New length in ticks. / 新しい長さ")
    tone: Pitch | None = Field(None, description=_PITCH_DESC)
    lyric: str | None = Field(None, description="New lyric. / 新しい歌詞")
    tuning: int | None = Field(None, description="Fine tuning in cents. / 微調整（セント）")
    vibrato: Vibrato | None = Field(None, description="Vibrato fields to change; length > 0 turns it on. / 変更するビブラート項目")
    phoneme_overrides: list[PhonemeOverride] | None = Field(
        None, description="Phoneme timing per phoneme of the note. / 音符内の音素ごとのタイミング")


def _notes_payload(notes: list[NoteIn]) -> list[dict]:
    return [{"position": n.position, "duration": n.duration, "tone": music.to_midi(n.tone), "lyric": n.lyric}
            for n in notes]


def _edit_payload(e: NoteEdit) -> dict:
    d: dict[str, Any] = {"index": e.index}
    for k in ("position", "duration", "lyric", "tuning"):
        if getattr(e, k) is not None:
            d[k] = getattr(e, k)
    if e.tone is not None:
        d["tone"] = music.to_midi(e.tone)
    if e.vibrato is not None:
        d["vibrato"] = e.vibrato.values()
    if e.phoneme_overrides:
        d["phoneme_overrides"] = [o.model_dump(exclude_none=True) for o in e.phoneme_overrides]
    return d


def _split(text: str, language: str) -> tuple[list[str], list[str]]:
    tokens, warnings, _lang = lyric_text.split_lyrics(text, language)
    if not tokens:
        raise OpenUtauError("No lyrics found in the text", "テキストに歌詞が見つかりません")
    return tokens, warnings


_LIVE_ONLY = ("only work without path (on the project open in OpenUtau)", "は path なし（OpenUtau のプロジェクト）でのみ使えます")
_FILE_ONLY = ("only work with path (a new .ustx file)", "は path 指定（新しい .ustx）でのみ使えます")


def _refuse(where: tuple[str, str], **given) -> None:
    """Refuse arguments that do not apply in this mode, instead of silently ignoring them."""
    bad = ", ".join(k for k, v in given.items() if v not in (None, False))
    if bad:
        raise OpenUtauError(f"{bad} {where[0]}", f"{bad} {where[1]}")


def _edit_file(path: str, fn):
    path = os.path.abspath(path)
    project = ustx.load(path)
    result = fn(project)
    ustx.save(project, path)
    return result


def _note(vp: dict, i: int) -> dict:
    if not 0 <= i < len(vp["notes"]):
        raise OpenUtauError(f"Note {i} does not exist", f"音符 {i} は存在しません")
    return vp["notes"][i]


# ======================= app & status =======================

@_tool("OpenUtau status", read_only=True, idempotent=True)
def openutau_status() -> dict:
    """Check whether OpenUtau is running and the bridge plugin answers; call this first in every session.
    Returns running, bridge, exe, hint (what to do if something is missing) and, when connected, project (same as
    get_project without expressions). Changes nothing. Use launch_openutau next if it is not running.
    / OpenUtau が起動しているか、ブリッジが応答するかを確認します。最初に呼んでください。
    running・bridge・hint（対処法）と、接続時は project を返します。何も変更しません。"""
    info = app.status()
    if info["bridge"]:
        info["project"] = bridge.call("project.get")
    return info


_GUIDE_NOTE = ("\n\n---\nNote for agents without the skill: files this guide mentions next to it (voicebanks.md, "
               "mix_stems.py, scripts/) live in the skill folder of the repository and are not part of this server. "
               "Skip the steps that need them if they are not available.\n")


FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(?:.*?\r?\n)??---[ \t]*(?:\r?\n|\Z)", re.S)  # empty or at end of file too


def _guide_text() -> str:
    """skill/SKILL.md without its front matter (bundled next to this file in wheels and the single-file build)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "SKILL.md"), os.path.join(here, "..", "..", "skill", "SKILL.md")):
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                text = f.read()
            return re.sub(FRONT_MATTER, "", text, count=1).lstrip() + _GUIDE_NOTE
    raise OpenUtauError("Usage guide not found", "使い方ガイドが見つかりません")


@_tool("Usage guide", read_only=True, idempotent=True)
def usage_guide() -> str:
    """Return the full workflow and quality rules for making good vocals with this server, as Markdown (the same
    text as the Claude skill). Read it once before a song task; skip it if the openutau skill is already loaded.
    Changes nothing. / この MCP で良い歌声を作るための手順と品質ルールの全文（Markdown、Claude 用スキルと同じ）。
    曲作りの前に一度読んでください。何も変更しません。"""
    return _guide_text()


@_tool("Launch OpenUtau")
def launch_openutau(
    project_path: Annotated[str | None, Field(
        description="Project to open (.ustx, .ust, .vsqx, .mid, ...). Omit to start empty. / 開くプロジェクト（省略可）")] = None,
) -> dict:
    """Start OpenUtau with the bridge plugin and wait until the bridge answers (up to about 60 s). If it is
    already running, only opens project_path there (like open_project). Returns status fields (running, bridge,
    hint). Use openutau_status first to see whether this is needed. / OpenUtau を起動し、ブリッジの応答を待ちます
    （最大約60秒）。起動済みなら project_path を開くだけです。状態（running・bridge・hint）を返します。"""
    return app.launch(project_path)


@_tool("Close OpenUtau", destructive=True, idempotent=True)
def close_openutau(force: Force = False) -> dict:
    """Close OpenUtau. Refuses when the project has unsaved changes unless force=true, which discards them; call
    save_project first to keep them. Returns closed and the processes stopped. / OpenUtau を終了します。未保存の変更が
    あれば force=true でない限り中止します（true で破棄）。残すなら先に save_project。"""
    return app.close(force)


# ======================= project =======================

@_tool("Get project", read_only=True, idempotent=True)
def get_project(path: FilePath = None) -> dict:
    """Summary of the project: file_path, key, tempos, time_signatures, tracks (track, name, singer, phonemizer,
    renderer, volume, pan, mute, solo) and voice_parts (part, name, track, position, duration, note_count). The live
    project also returns saved and expressions (abbr, name, type, min, max, default) for set_curve and
    set_note_expression. Use list_notes for the notes of one part. Changes nothing.
    / プロジェクトの概要（キー・テンポ・拍子・トラック・ボイスパート）。ライブでは saved と表情一覧 expressions も返します。
    音符は list_notes。何も変更しません。"""
    if path:
        path = os.path.abspath(path)
        return ustx.summary(ustx.load(path), path)
    return {**bridge.call("project.get"), "expressions": bridge.call("expressions.list")}


@_tool("New project", destructive=True)
def new_project(
    path: Annotated[str | None, Field(
        description="Create this new .ustx file (one track, no parts) instead of a new project in OpenUtau. "
                    "/ この .ustx ファイルを新規作成（1トラック、パートなし）")] = None,
    bpm: Annotated[float | None, Field(description="Tempo in BPM, 10..1000 (default 120). / テンポ（既定 120）")] = None,
    singer: Singer = None,
    phonemizer: Phonemizer = None,
    name: Annotated[str | None, Field(description="Project name (file mode; default: file name). / プロジェクト名")] = None,
    overwrite: Annotated[bool, Field(description="Replace an existing file at path. / 既存ファイルを置き換える")] = False,
    force: Force = False,
) -> dict:
    """Start a new empty project. With path: write a new .ustx file (OpenUtau may be closed; singer, phonemizer,
    name and overwrite apply only here). Without path: replace the project open in OpenUtau (force=true discards its
    unsaved changes). Returns the project summary like get_project. Use open_project for an existing file.
    / 新規プロジェクト。path 指定で新しい .ustx を作成（singer・phonemizer・name・overwrite はこの場合のみ）、
    省略で OpenUtau に新規プロジェクトを作ります（force=true で未保存の変更を破棄）。概要を返します。"""
    if path:
        path = os.path.abspath(path)
        if not path.lower().endswith(".ustx"):  # checked first: overwrite must never replace another kind of file
            raise OpenUtauError(f"Project path must end with .ustx: {path}", f"パスは .ustx で終わる必要があります: {path}")
        if os.path.exists(path) and not overwrite:
            raise OpenUtauError(f"{path} exists; pass overwrite=true", f"{path} は既に存在します。overwrite=true を指定してください")
        _refuse(_LIVE_ONLY, force=force)
        sid, ph = _singer(singer, phonemizer)
        project = ustx.new_project(bpm or 120, sid, ph, name or os.path.splitext(os.path.basename(path))[0])
        ustx.save(project, path)
        return ustx.summary(project, path)
    _refuse(_FILE_ONLY, singer=singer, phonemizer=phonemizer, name=name, overwrite=overwrite)
    out = bridge.call("project.new", force=force)
    return bridge.call("tempo.set", bpm=bpm, tick=0) if bpm else out


@_tool("Open or import project", destructive=True)
def open_project(
    path: Annotated[str, Field(description="Project file: .ustx, .ust, .vsqx, .mid, .musicxml, .svp, ... / プロジェクトファイル")],
    force: Force = False,
    import_tracks: Annotated[bool, Field(
        description="true adds the file's tracks to the open project instead of replacing it. / true で現在のプロジェクトにトラックを追加")] = False,
    import_tempo: Annotated[bool | None, Field(
        description="With import_tracks: also take the file's tempo (default: OpenUtau decides). / 取り込み時にテンポも使う")] = None,
) -> dict:
    """Open a project file in OpenUtau (needs the bridge), replacing the current project; force=true discards its
    unsaved changes. import_tracks=true instead adds the file's tracks to the current project. Returns the project
    summary like get_project. To edit a .ustx without OpenUtau, pass its path to the other tools instead.
    / プロジェクトを OpenUtau で開きます（force=true で未保存の変更を破棄）。import_tracks=true なら現在のプロジェクトに
    トラックを追加します。概要を返します。"""
    if import_tracks:
        _refuse(("does not apply with import_tracks=true (nothing is discarded)", "は import_tracks=true では使えません（何も破棄されません）"), force=force)
        return bridge.call("project.import", path=os.path.abspath(path), import_tempo=import_tempo)
    _refuse(("only works with import_tracks=true", "は import_tracks=true でのみ使えます"), import_tempo=import_tempo is not None)
    return bridge.call("project.open", path=os.path.abspath(path), force=force)


@_tool("Save project", destructive=True, idempotent=True)
def save_project(
    path: Annotated[str | None, Field(
        description="Save as this .ustx (overwrites it). Omit to save to the current file. / 保存先 .ustx（上書き）。省略で現在のファイル")] = None,
) -> dict:
    """Save the project open in OpenUtau as .ustx: to path (Save As, overwriting that file) or to its current file.
    Returns the project summary with saved=true. File-mode edits (path= on other tools) are saved as they happen and
    need no save. / OpenUtau のプロジェクトを .ustx で保存します（path 指定で名前を付けて保存、上書き）。概要を返します。
    path 指定の編集は即保存されるので不要です。"""
    if path and not path.lower().endswith(".ustx"):
        raise OpenUtauError(f"Save path must end with .ustx: {path}", f"保存先は .ustx で終わる必要があります: {path}")
    return bridge.call("project.save", path=os.path.abspath(path) if path else None)


def _time_signature(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", text)
    if not m or not 1 <= int(m[1]) <= 32 or int(m[2]) not in (1, 2, 4, 8, 16, 32):
        raise OpenUtauError(f"Bad time signature {text!r}: use e.g. 4/4, 3/4, 6/8", f"拍子 {text!r} が不正です（例：4/4、3/4、6/8）")
    return int(m[1]), int(m[2])


def _key(key: int | str) -> int:
    if isinstance(key, str) and not key.strip().isdigit():
        return music.to_midi(key.strip() + "4") % 12
    if not 0 <= int(key) <= 11:
        raise OpenUtauError("Key must be 0..11 or a name like F#", "キーは 0〜11 か F# などの音名にしてください")
    return int(key)


@_tool("Set tempo, time signature, key", destructive=True, idempotent=True)
def update_project(
    path: FilePath = None,
    bpm: Annotated[float | None, Field(description="Tempo in BPM, 10..1000, set at tempo_tick. / テンポ")] = None,
    tempo_tick: Annotated[int, Field(
        description="Tick of the tempo change (0 = song start). / テンポ変更の位置（ティック、0 = 先頭）")] = 0,
    remove_tempo: Annotated[bool, Field(
        description="true removes the tempo change at tempo_tick (not tick 0). / true で tempo_tick のテンポ変更を削除")] = False,
    time_signature: Annotated[str | None, Field(description='Time signature such as "4/4", "3/4", "6/8". / 拍子')] = None,
    time_signature_bar: Annotated[int, Field(description="Bar where it starts (0 = first bar). / 拍子変更の小節")] = 0,
    key: Annotated[int | str | None, Field(description='Key: 0 = C ... 11 = B, or a name like "F#", "Bb". / キー')] = None,
) -> dict:
    """Change song-wide settings: tempo (or a tempo change at a tick, or remove one), time signature (at a bar),
    key. Give only what changes. Live, each setting is its own undo step. Returns the project summary like
    get_project. Use update_track / update_part for tracks and parts.
    / 曲全体の設定を変えます：テンポ（途中のテンポ変更の追加・削除）、拍子（小節指定）、キー。変える項目だけ指定。
    ライブでは項目ごとに1回の取り消し単位。概要を返します。"""
    if bpm is None and not remove_tempo and time_signature is None and key is None:
        raise OpenUtauError("Nothing to change: give bpm, remove_tempo, time_signature or key",
                            "変更する項目がありません（bpm・remove_tempo・time_signature・key）")
    if remove_tempo and (bpm is not None or tempo_tick == 0):
        raise OpenUtauError("remove_tempo needs a tempo_tick other than 0 and no bpm",
                            "remove_tempo には 0 以外の tempo_tick が必要で、bpm は指定できません")
    sig = _time_signature(time_signature) if time_signature is not None else None
    k = _key(key) if key is not None else None
    if path:
        def fn(p):
            if bpm is not None:
                ustx.set_tempo(p, bpm, tempo_tick)
            if remove_tempo:
                if not any(t["position"] == tempo_tick for t in p.get("tempos") or []):
                    raise OpenUtauError(f"No tempo change at tick {tempo_tick}", f"ティック {tempo_tick} にテンポ変更はありません")
                p["tempos"] = [t for t in p.get("tempos") or [] if t["position"] != tempo_tick]
            if sig:
                ts = [t for t in p.get("time_signatures") or [] if t.get("bar_position", 0) != time_signature_bar]
                ts.append({"bar_position": time_signature_bar, "beat_per_bar": sig[0], "beat_unit": sig[1]})
                p["time_signatures"] = sorted(ts, key=lambda t: t["bar_position"])
            if k is not None:
                p["key"] = k
            return ustx.summary(p, os.path.abspath(path))
        return _edit_file(path, fn)
    out = None
    if bpm is not None:
        out = bridge.call("tempo.set", bpm=bpm, tick=tempo_tick)
    if remove_tempo:
        out = bridge.call("tempo.remove", tick=tempo_tick)
    if sig:
        out = bridge.call("timesig.set", beat_per_bar=sig[0], beat_unit=sig[1], bar=time_signature_bar)
    if k is not None:
        out = bridge.call("key.set", key=k)
    return out


@_tool("Undo or redo")
def undo_redo(
    action: Annotated[Literal["undo", "redo"], Field(
        description='"undo" reverts the last edit, "redo" re-applies the last undone one. / 取り消し・やり直し')] = "undo",
) -> dict:
    """Undo or redo one edit in OpenUtau (each live tool call is one undo step). Needs the bridge; file-mode edits
    (path=) cannot be undone. Returns the project summary like get_project.
    / OpenUtau で編集を1回取り消す・やり直します（ライブ操作1回 = 1単位）。path 指定の編集は取り消せません。概要を返します。"""
    return bridge.call(action)


# ======================= singers & phonemizers =======================

@_tool("List singers", read_only=True, idempotent=True)
def list_singers(
    source: Annotated[Literal["openutau", "disk"], Field(
        description='"openutau" (default): singers OpenUtau has loaded (needs the bridge). "disk": read the Singers '
                    'folders directly, OpenUtau may be closed. / 読み込み元')] = "openutau",
    refresh: Annotated[bool, Field(
        description="openutau only: rescan the Singers folder first, so newly installed voicebanks appear without "
                    "restarting OpenUtau. / 先に Singers フォルダーを再読み込み")] = False,
) -> list:
    """List the installed voicebanks (singers): id (use it as singer elsewhere), name, type, location,
    default_phonemizer and, from OpenUtau, supported renderers. Singers without a default phonemizer get a
    suggested_phonemizer (a guess: confirm with rank_phonemizers). Use get_singer for one voicebank's details.
    / 音源（歌手）一覧：ID・名前・種類・場所・既定の音素化器（OpenUtau からはレンダラーも）。既定が無い歌手には
    suggested_phonemizer を付けます。1つの詳細は get_singer。"""
    if source == "disk":
        _refuse(("only works with source=\"openutau\"", "は source=\"openutau\" でのみ使えます"), refresh=refresh)
        return voicebanks.list_voicebanks()
    singers = bridge.call("singers.refresh", timeout=300) if refresh else bridge.call("singers.list")
    banks = {b["id"]: b for b in voicebanks.list_voicebanks()}
    for s in singers:
        if not s.get("default_phonemizer") and s.get("id") in banks:
            s["suggested_phonemizer"] = voicebanks.suggest_phonemizer(banks[s["id"]])
    return singers


@_tool("Get singer details", read_only=True, idempotent=True)
def get_singer(
    singer: Annotated[str, Field(description="Voicebank id or name (see list_singers). / 音源の ID か名前")],
    alias_query: Annotated[str | None, Field(
        description='Search the oto.ini aliases for this substring ("" lists all), e.g. "- ka" or "a k". '
                    "/ oto.ini のエイリアスを部分一致で検索")] = None,
    limit: Annotated[int, Field(description="Most aliases returned by alias_query (default 50). / 検索結果の上限")] = 50,
) -> dict:
    """Read one voicebank from disk (OpenUtau may be closed): info (id, name, author, default_phonemizer),
    alias_count, oto_sets (set name: alias count), sample_aliases (first 30). With alias_query also aliases
    (total, results: alias, set, file, offsets). Use it to check that the sounds a phonemizer asks for exist.
    / 音源の詳細をディスクから読みます：情報、エイリアス数、oto セット。alias_query で oto.ini のエイリアスを検索します。"""
    bank = voicebanks.find_voicebank(singer)
    entries = voicebanks.otos(bank)
    sets: dict[str, int] = {}
    for e in entries:
        sets[e["set"]] = sets.get(e["set"], 0) + 1
    out = {**bank, "alias_count": len(entries), "oto_sets": sets, "sample_aliases": [e["alias"] for e in entries[:30]]}
    if alias_query is not None:
        hits = [e for e in entries if alias_query in e["alias"]]
        out["aliases"] = {"total": len(hits), "results": hits[:max(1, limit)]}
    return out


@_tool("List phonemizers", read_only=True, idempotent=True)
def list_phonemizers(
    language: Annotated[str | None, Field(description='Filter by language tag, e.g. "EN", "JA", "ZH". / 言語で絞り込み')] = None,
) -> list:
    """List the phonemizers installed in OpenUtau (needs the bridge): type (full name to pass as phonemizer), name,
    tag, language, author. Use rank_phonemizers to pick the best one for a voicebank. Changes nothing.
    / OpenUtau に入っている音素化器一覧（type・name・tag・language）。音源に最適なものは rank_phonemizers。"""
    return bridge.call("phonemizers.list", language=language)


_SAMPLE_WORDS = {
    "EN": "hello world this is a test we sing beautiful songs of light and love through the night",
    "JA": "さくら さくら やよいの そらは みわたす かぎり きゃっと しゅんかん",
}


@_tool("Rank phonemizers for a singer", read_only=True, idempotent=True)
def rank_phonemizers(
    singer: Annotated[str, Field(description="Voicebank id or name (see list_singers). / 音源の ID か名前")],
    language: Annotated[str | None, Field(description='"EN", "JA" or omit for both. / 言語（省略で両方）')] = None,
    text: Annotated[str | None, Field(description="Your own lyrics to test instead of the built-in samples. / 試す歌詞")] = None,
) -> dict:
    """Find the best phonemizer for a singer: phonemizes sample lyrics with each installed classic phonemizer and
    scores the share of requested sounds the voicebank has (1.0 = all). Needs the bridge; can take a minute.
    Returns best (type), best_tag and ranking (type, tag, score, phonemes, missing, error). Nothing in the project
    changes. / 各音素化器でサンプル歌詞を音素化し、音源にある音の割合で順位付けします（1.0 = 全部）。best と ranking を
    返します。プロジェクトは変更しません。"""
    langs = [language.upper()] if language else ["EN", "JA"]
    out = []
    for lang in langs:
        words = _split(text or _SAMPLE_WORDS.get(lang, _SAMPLE_WORDS["EN"]), "ja" if lang == "JA" else "en")[0]
        words = [w for w in words if not w.startswith("+")]
        out += bridge.call("phonemizers.rank", timeout=300, singer=singer, language=lang, words=words)["ranking"]
    # Converters ("EN to JA") turn English into Japanese sounds; on a tie, a native phonemizer is the better pick.
    out.sort(key=lambda r: (r["score"], " to " not in r["tag"], r["phonemes"]), reverse=True)
    best = next((r for r in out if r["score"] > 0 and not r["error"]), None)
    # Coverage often ties (rich banks cover several styles); then the bank author's default is the better pick.
    default = next((s.get("default_phonemizer") for s in bridge.call("singers.list") if s.get("id") == singer), None)
    pick = next((r for r in out if r["type"] == default and not r["error"]), None)
    if best and pick and pick["score"] >= best["score"] - 0.03:
        best = pick
    return {"singer": singer, "best": best and best["type"], "best_tag": best and best["tag"], "ranking": out}


# ======================= tracks & parts =======================

_PHONEMIZER_TAGS = {
    "ja vcv & cvvc": "JapanesePresampPhonemizer", "ja vcv": "JapaneseVCVPhonemizer", "ja cvvc": "JapaneseCVVCPhonemizer",
    "en arpa": "ArpasingPhonemizer", "en vccv": "EnglishVCCVPhonemizer", "en to ja": "ENtoJAPhonemizer",
    "en x-sampa": "EnXSampaPhonemizer",
}


def _phonemizer_type(name: str | None) -> str | None:
    """Full type name from a full name, built-in class name or common tag (offline: no plugin list available)."""
    if not name:
        return None
    if "." in name:
        return name
    cls = _PHONEMIZER_TAGS.get(name.lower(), name)
    return f"OpenUtau.Plugin.Builtin.{cls}"


def _singer(query: str | None, phonemizer: str | None) -> tuple[str | None, str | None]:
    """Voicebank id + phonemizer (given > voicebank default > JapanesePresampPhonemizer)."""
    if not query:
        return None, _phonemizer_type(phonemizer)
    bank = voicebanks.find_voicebank(query)
    ph = _phonemizer_type(phonemizer) or bank.get("default_phonemizer") or \
        "OpenUtau.Plugin.Builtin.JapanesePresampPhonemizer"
    return bank["id"], ph


Renderer = Annotated[str | None, Field(
    description='Renderer, e.g. "CLASSIC", "WORLDLINE-R", "DIFFSINGER" (live only; default: the singer\'s). / レンダラー（ライブのみ）')]


@_tool("Add track")
def add_track(
    path: FilePath = None,
    singer: Singer = None,
    phonemizer: Phonemizer = None,
    name: Annotated[str | None, Field(description="Track name (default Track<n>). / トラック名")] = None,
    renderer: Renderer = None,
) -> dict:
    """Add a track at the end. Setting a singer also applies its default phonemizer (and, live, a suitable
    renderer) unless given. Returns track (its index); live also summary. Add parts to it with add_part; change it
    later with update_track. / トラックを末尾に追加します。歌手を指定すると既定の音素化器（ライブではレンダラーも）を
    設定します。track（番号）を返します。パートは add_part。"""
    if path:
        _refuse(_LIVE_ONLY, renderer=renderer)
        sid, ph = _singer(singer, phonemizer)
        return _edit_file(path, lambda p: {"track": ustx.add_track(p, name, sid, ph)})
    return bridge.call("track.add", singer=singer, phonemizer=phonemizer, name=name, renderer=renderer)


@_tool("Update track", destructive=True, idempotent=True)
def update_track(
    track: Track,
    path: FilePath = None,
    singer: Singer = None,
    phonemizer: Phonemizer = None,
    name: Annotated[str | None, Field(description="New track name. / 新しいトラック名")] = None,
    renderer: Renderer = None,
    volume: Annotated[float | None, Field(description="Volume in dB, -24..12 (0 = unchanged level). / 音量（dB）")] = None,
    pan: Annotated[float | None, Field(description="Pan -100 (left)..100 (right). / パン")] = None,
    mute: Annotated[bool | None, Field(description="Mute the track. / ミュート")] = None,
    solo: Annotated[bool | None, Field(description="Solo the track. / ソロ")] = None,
) -> dict:
    """Change a track: singer (also applies its default phonemizer unless phonemizer is given), phonemizer, name,
    renderer (live only), volume, pan, mute, solo. Give only what changes. An unknown phonemizer fails with the
    installed ones for that language. Returns the track's new settings (live: project summary). Use add_track for a
    new track, remove_track to delete one. / トラックを変更します（歌手・音素化器・名前・レンダラー（ライブのみ）・
    音量・パン・ミュート・ソロ）。変える項目だけ指定。"""
    if path:
        _refuse(_LIVE_ONLY, renderer=renderer)

        def fn(p):
            t = ustx.track(p, track)
            if singer:
                sid, ph = _singer(singer, phonemizer)
                t["singer"], t["phonemizer"], t["renderer_settings"] = sid, ph, {}
            elif phonemizer:
                t["phonemizer"] = _phonemizer_type(phonemizer)
            mix = (("volume", None if volume is None else min(max(volume, -24), 12)),
                   ("pan", None if pan is None else min(max(pan, -100), 100)))  # the plugin clamps the same way live
            for key, v in (("track_name", name), *mix, ("mute", mute), ("solo", solo)):
                if v is not None:
                    t[key] = v
            return ustx.summary(p)["tracks"][track]
        return _edit_file(path, fn)
    return bridge.call("track.update", track=track, singer=singer, phonemizer=phonemizer, name=name,
                       renderer=renderer, volume=volume, pan=pan, mute=mute, solo=solo)


@_tool("Remove track", destructive=True)
def remove_track(track: Track) -> dict:
    """Delete a track and all its parts and notes from the project open in OpenUtau (one undo step; undo_redo
    brings it back). Later tracks shift down by one. Returns the project summary. To silence a track instead, use
    update_track mute=true. / トラックとそのパート・音符を削除します（undo_redo で戻せます）。後ろのトラック番号は1つ
    繰り上がります。消さずに無音にするなら update_track の mute。"""
    return bridge.call("track.remove", track=track)


@_tool("Add voice part")
def add_part(
    track: Track,
    path: FilePath = None,
    position: Annotated[int, Field(description="Start tick in the song (0 = start). / 曲中の開始ティック")] = 0,
    duration: Annotated[int, Field(description="Length in ticks (7680 = 4 bars of 4/4). / 長さ（ティック）")] = 7680,
    name: Annotated[str | None, Field(description='Part name (default "New Part"). / パート名')] = None,
) -> dict:
    """Add an empty voice part to a track. Notes go in with add_notes or add_melody; parts grow to fit their notes,
    and update_part fit_to_notes=true trims one to the next bar line. Returns part (its voice part index); live also
    summary. / トラックに空のボイスパートを追加します。音符は add_notes か add_melody。part（番号）を返します。"""
    if path:
        return _edit_file(path, lambda p: {"part": ustx.add_voice_part(p, track, position, duration, name or "New Part")})
    return bridge.call("part.add", track=track, position=position, duration=duration, name=name)


def _bar_ticks(time_signatures: list[dict] | None) -> int:
    ts = (time_signatures or [{}])[0]
    return ts.get("beat_per_bar", 4) * 1920 // ts.get("beat_unit", 4)


@_tool("Update voice part", destructive=True, idempotent=True)
def update_part(
    part: Part,
    path: FilePath = None,
    name: Annotated[str | None, Field(description="New part name. / 新しいパート名")] = None,
    position: Annotated[int | None, Field(description="New start tick in the song. / 新しい開始ティック")] = None,
    track: Annotated[int | None, Field(description="Move the part to this track index. / 移動先のトラック番号")] = None,
    duration: Annotated[int | None, Field(description="New length in ticks. / 新しい長さ（ティック）")] = None,
    fit_to_notes: Annotated[bool, Field(
        description="true sets the length to end on the first bar line after the last note (instead of duration). "
                    "/ true で最後の音符の後の最初の小節線までの長さに")] = False,
) -> dict:
    """Rename, move (position, track) or resize a voice part; fit_to_notes=true trims or extends it to the first bar
    line after its last note. Notes keep their part-relative positions. Returns the part's new values (live: project
    summary). Use remove_part to delete it. / ボイスパートの名前変更・移動・長さ変更。fit_to_notes=true で最後の音符の
    後の小節線に合わせます。音符の相対位置は変わりません。"""
    if fit_to_notes and duration is not None:
        raise OpenUtauError("Give duration or fit_to_notes, not both", "duration と fit_to_notes は同時に指定できません")
    if path:
        def fn(p):
            vp = ustx.voice_part(p, part)
            if fit_to_notes:
                vp["duration"] = music.fitted_length(vp["notes"], _bar_ticks(
                    [{"beat_per_bar": t.get("beat_per_bar", 4), "beat_unit": t.get("beat_unit", 4)}
                     for t in p.get("time_signatures") or []]))
            if duration is not None:
                if duration <= 0:
                    raise OpenUtauError("Duration must be positive", "長さは正の値にしてください")
                vp["duration"] = int(duration)
            if position is not None:
                if position < 0:
                    raise OpenUtauError("Position must be >= 0", "位置は 0 以上にしてください")
                vp["position"] = int(position)
            if track is not None:
                ustx.track(p, track)
                vp["track_no"] = track
            if name is not None:
                vp["name"] = name
            return ustx.summary(p)["voice_parts"][part]
        return _edit_file(path, fn)
    if fit_to_notes:
        notes = bridge.call("notes.list", part=part)["notes"]
        duration = music.fitted_length(notes, _bar_ticks(bridge.call("project.get").get("time_signatures")))
    return bridge.call("part.update", part=part, name=name, position=position, track=track, duration=duration)


@_tool("Remove voice part", destructive=True)
def remove_part(part: Part) -> dict:
    """Delete a voice part and its notes from the project open in OpenUtau (one undo step; undo_redo brings it
    back). Later parts shift down by one. Returns the project summary. To clear notes but keep the part, use
    delete_notes. / ボイスパートと音符を削除します（undo_redo で戻せます）。パートを残して音符だけ消すなら delete_notes。"""
    return bridge.call("part.remove", part=part)


# ======================= notes & lyrics =======================

def _add(path: str | None, part: int, notes: list[dict]) -> dict:
    if not path:
        return bridge.call("notes.add", part=part, notes=notes)

    def fn(p):
        vp = ustx.voice_part(p, part)
        added = ustx.add_notes(vp, notes)
        return {"added": added, "part_duration": vp["duration"], "note_count": len(vp["notes"])}
    return _edit_file(path, fn)


@_tool("List notes", read_only=True, idempotent=True)
def list_notes(part: Part, path: FilePath = None) -> dict:
    """List the notes of a voice part, sorted by position: index, position, duration, tone, lyric, tuning, vibrato,
    pitch (snap_first, points), phoneme_overrides (live also expressions). Also returns the part's position and
    duration. Use the indexes with edit_notes, set_lyrics, delete_notes. For the sung phonemes use list_phonemes.
    / ボイスパートの音符一覧（番号・位置・長さ・音高・歌詞・ビブラート・ピッチ点など）。番号は edit_notes などで使います。"""
    if path:
        vp = ustx.voice_part(ustx.load(os.path.abspath(path)), part)
        return {"part": part, "position": vp.get("position", 0), "duration": vp.get("duration", 0),
                "notes": [ustx.note_info(i, n) for i, n in enumerate(vp["notes"])]}
    return bridge.call("notes.list", part=part)


@_tool("Add notes")
def add_notes(
    part: Part,
    notes: Annotated[list[NoteIn], Field(description="Notes to add, positions relative to the part. / 追加する音符")],
    path: FilePath = None,
) -> dict:
    """Add notes given one by one (position, duration, tone, lyric); the part grows if needed. Use add_melody
    instead to write a phrase from lyrics text and a melody string. Returns added (new note indexes), part_duration,
    note_count. / 音符を1つずつ指定して追加します（必要ならパートを延長）。歌詞テキストとメロディからなら add_melody。"""
    return _add(path, part, _notes_payload(notes))


@_tool("Add melody with lyrics")
def add_melody(
    part: Part,
    lyrics: Annotated[str | None, Field(
        description='Lyrics text, split into one lyric per note (e.g. "さくら さくら" or "Hel-lo world"). / 歌詞テキスト')] = None,
    melody: Annotated[str | None, Field(
        description='Space-separated PITCH:BEATS, r = rest, beats in quarter notes (decimals or 1/2), e.g. '
                    '"A4:1 A4:1 B4:2 r:1/2 C5:3/2". / 「音名:拍」の並び（r = 休符）')] = None,
    durations: Annotated[int | list[int] | None, Field(
        description="Without melody: note length(s) in ticks; a list's last value repeats (default 480). / 長さ（ティック）")] = None,
    tones: Annotated[Pitch | list[Pitch] | None, Field(
        description="Without melody: pitch(es); a list's last value repeats (default C4 = 60). / 音高")] = None,
    start_tick: Annotated[int, Field(description="Tick of the first note, relative to the part. / 最初の音符の位置")] = 0,
    language: Language = "auto",
    path: FilePath = None,
) -> dict:
    """Write a sung phrase as new notes from start_tick. With melody: one lyric per sounding note (must match;
    "+" holds a syllable; lyrics optional). Without melody: one note per lyric, with durations and tones. Use
    add_notes for exact notes, set_lyrics to change the words of existing notes. Returns lyrics (the split),
    warnings, added, part_duration, note_count. / 歌詞とメロディから新しい音符を作ります。melody ありなら音の数と歌詞の
    数が一致する必要があります（「+」で伸ばす）。melody なしなら durations・tones で並べます。既存の音符の歌詞は set_lyrics。"""
    tokens, warnings = _split(lyrics, language) if lyrics else (None, [])
    if melody:
        if durations is not None or tones is not None:
            raise OpenUtauError("durations and tones only work without melody", "durations・tones は melody なしでのみ使えます")
        notes = music.melody_notes(melody, tokens, start_tick)
    elif tokens:
        notes = music.layout_notes(tokens, start_tick, 480 if durations is None else durations, 60 if tones is None else tones)
    else:
        raise OpenUtauError("Give lyrics, melody or both", "lyrics か melody（または両方）を指定してください")
    return {"lyrics": tokens, "warnings": warnings, **_add(path, part, notes)}


@_tool("Set lyrics on existing notes", destructive=True, idempotent=True)
def set_lyrics(
    part: Part,
    text: Annotated[str | None, Field(
        description='Lyrics text, split into one lyric per note like add_melody, e.g. "ゆうやけ こやけ". / 分割する歌詞テキスト')] = None,
    lyrics: Annotated[list[str] | None, Field(
        description='Exact lyrics, one per note, written as given (no splitting), e.g. ["la", "+", "a"]. / そのまま書く歌詞')] = None,
    start_index: Annotated[int, Field(description="Index of the first note to change. / 最初に変える音符の番号")] = 0,
    language: Language = "auto",
    path: FilePath = None,
) -> dict:
    """Change the lyrics of existing notes in order from start_index; positions and pitches stay. Give text (split
    per note) or lyrics (exact, one per note). Use add_melody to create new notes with lyrics; split_lyrics previews a
    split. Returns lyrics, warnings, changed, first. / 既存の音符の歌詞を start_index から順に書き換えます（位置・音高は
    そのまま）。text（分割）か lyrics（そのまま）を指定。新しい音符は add_melody。"""
    if (text is None) == (lyrics is None):
        raise OpenUtauError("Give text or lyrics (one of them)", "text か lyrics のどちらか一方を指定してください")
    tokens, warnings = _split(text, language) if text is not None else (lyrics, [])
    if not tokens:
        raise OpenUtauError("'lyrics' is empty", "'lyrics' が空です")
    if path:
        def fn(p):
            vp = ustx.voice_part(p, part)
            targets = [_note(vp, start_index + i) for i in range(len(tokens))]  # check all before changing any
            for note, lyric in zip(targets, tokens):
                note["lyric"] = str(lyric)
            return {"changed": len(tokens), "first": start_index}
        result = _edit_file(path, fn)
    else:
        result = bridge.call("notes.lyrics", part=part, start=start_index, lyrics=tokens)
    return {"lyrics": tokens, "warnings": warnings, **result}


@_tool("Edit notes", destructive=True, idempotent=True)
def edit_notes(
    part: Part,
    edits: Annotated[list[NoteEdit] | None, Field(
        description="One entry per note: index plus the fields to change. / 音符ごとの変更")] = None,
    path: FilePath = None,
    vibrato: Annotated[Vibrato | None, Field(
        description="Vibrato fields for many notes at once (the notes in indices, or every note). / 複数の音符に同じビブラート")] = None,
    indices: Annotated[list[int] | None, Field(
        description="With vibrato: the notes that get it; omit for every note in the part. / vibrato を付ける音符（省略で全音符）")] = None,
) -> dict:
    """Edit notes in place by index: position, duration, tone, lyric, tuning, vibrato (any field; length > 0 turns it
    on), phoneme_overrides (per-phoneme offset ticks, preutter/overlap ms; 0 clears). vibrato + indices gives the same
    vibrato to many notes (omit indices for every note). Pitch curves are kept; OpenUtau clamps preutter/overlap to
    the sample. Use set_pitch for pitch curves, set_lyrics for many lyrics at once. Returns the edited notes (file:
    edited count). / 番号で指定した音符をその場で編集します（位置・長さ・音高・歌詞・微調整・ビブラート・音素タイミング）。
    vibrato と indices で複数の音符に同じビブラート（indices 省略で全音符）。ピッチ曲線は保持。ピッチ曲線は set_pitch。"""
    if not edits and vibrato is None:
        raise OpenUtauError("Give edits or vibrato", "edits か vibrato を指定してください")
    _refuse(("only works with vibrato", "は vibrato と一緒にのみ使えます"), indices=vibrato is None and indices is not None)

    def payload(count: int) -> list[dict]:
        out = [_edit_payload(e) for e in edits or []]
        if vibrato is not None:
            v = vibrato.values()
            out += [{"index": i, "vibrato": v} for i in (indices if indices is not None else range(count))]
        return out
    if path:
        def fn(p):
            vp = ustx.voice_part(p, part)
            targets = [(e, _note(vp, e["index"])) for e in payload(len(vp["notes"]))]  # check all before changing any
            for e, note in targets:
                ustx.edit_note(note, e)
            vp["duration"] = max(vp["duration"], max((n["position"] + n["duration"] for n in vp["notes"]), default=0))
            return {"edited": len({e["index"] for e, _ in targets})}
        return _edit_file(path, fn)
    count = len(bridge.call("notes.list", part=part)["notes"]) if vibrato is not None and indices is None else 0
    return bridge.call("notes.edit", part=part, edits=payload(count))


@_tool("Delete notes", destructive=True)
def delete_notes(part: Part, indices: Indices = None, path: FilePath = None) -> dict:
    """Delete notes by index; omitting indices deletes every note in the part (the part stays). Later notes shift
    down in index. Live it is one undo step; with path it is permanent. Returns deleted and note_count. Use
    remove_part to delete the part itself. An empty list is refused. / 番号で音符を削除します。indices 省略でパートの
    全音符（パートは残る）。空のリストは拒否します。ライブでは取り消し可、path 指定では元に戻せません。"""
    if indices == []:  # the plugin treats [] as "all": never wipe a part because a computed list came out empty
        raise OpenUtauError("indices is empty; omit it to delete every note", "indices が空です。全音符を消すなら省略してください")
    if path:
        def fn(p):
            vp = ustx.voice_part(p, part)
            drop = set(range(len(vp["notes"]))) if not indices else set(indices)
            for i in drop:
                _note(vp, i)
            vp["notes"] = [n for i, n in enumerate(vp["notes"]) if i not in drop]
            return {"deleted": len(drop), "note_count": len(vp["notes"])}
        return _edit_file(path, fn)
    return bridge.call("notes.delete", part=part, indices=indices)


@_tool("Set note expression", destructive=True, idempotent=True)
def set_note_expression(
    part: Part,
    abbr: Annotated[str, Field(
        description='Note expression: vel (velocity), vol, atk (attack), dec (decay), gen, bre, clr, ... '
                    "(see get_project expressions). / 音符の表情の略称")],
    value: Annotated[float | None, Field(description="New value within the expression's range; null resets to default. / 値（null で既定）")],
    indices: Indices = None,
) -> dict:
    """Set a per-note expression value (velocity, volume, attack, ...) on notes of a part in OpenUtau (needs the
    bridge; one undo step). For a curve that changes over time (dyn, tenc, brec, ...) use set_curve instead. Fails
    for curve-only expressions. Returns the changed notes. / 音符ごとの表情（vel・vol・atk など）を設定します。時間で変わる
    カーブ（dyn など）は set_curve。"""
    return bridge.call("notes.expression", part=part, abbr=abbr, value=value, indices=indices)


class PitchPoint(BaseModel):
    x: float = Field(description="Milliseconds from the note start (negative = before it). / 音符の開始からのミリ秒（負 = 前）")
    y: float = Field(description="Offset from the note's pitch in tenths of a semitone (10 = 1 semitone, -5 = a quarter tone "
                                 "flat). / 音符の音高からのずれ（0.1 半音単位、10 = 半音）")
    shape: str = Field("io", description="Curve to the next point: io (ease in-out), i, o, l (linear). / 次の点への曲線形状")


@_tool("Set note pitch curve", destructive=True, idempotent=True)
def set_pitch(
    part: Part,
    indices: Annotated[list[int], Field(description="Notes that get this curve. / 曲線を設定する音符の番号")],
    points: Annotated[list[PitchPoint], Field(description="At least 2 points, in time order. / 2点以上")],
    snap_first: Annotated[bool, Field(
        description="true: the first point starts from the previous note's pitch (a normal slide; its y is "
                    "ignored). false: start where you set it (scoops). / true で前の音から始める")] = True,
) -> dict:
    """Replace the pitch curve of notes in OpenUtau (scoops, falls, drifts, overshoot; needs the bridge; one undo
    step). Examples: scoop up (snap_first=false): [{x:-40,y:-20},{x:60,y:0}]; fall at a phrase end on a 600 ms note:
    [{x:-40,y:0},{x:40,y:0},{x:420,y:0},{x:600,y:-30,shape:"i"}]. For a part-wide deviation curve use set_curve
    abbr=pitd. Returns the changed notes. / 音符のピッチ曲線を置き換えます（しゃくり・フォール・揺れ）。点は2つ以上。"""
    return bridge.call("notes.pitch", part=part, indices=indices,
                       points=[p.model_dump() for p in points], snap_first=snap_first)


@_tool("Get expression curve", read_only=True, idempotent=True)
def get_curve(part: Part, abbr: Abbr) -> dict:
    """Read an expression curve of a voice part in OpenUtau (dyn, pitd, tenc, brec, genc, voic, ...): points as
    [tick, value] (part-relative), min, max, default. Changes nothing. Draw one with set_curve.
    / パートの表情カーブを読みます：[ティック, 値] の点、min・max・default。描くのは set_curve。"""
    return bridge.call("curve.get", part=part, abbr=abbr)


@_tool("Set expression curve", destructive=True, idempotent=True)
def set_curve(
    part: Part,
    abbr: Abbr,
    points: Annotated[list[list[float]] | None, Field(
        description="[tick, value] pairs, part-relative ticks, joined by straight lines, e.g. [[0,0],[960,-60]]. "
                    "Omit or [] to reset the curve to its default. / [ティック, 値] の点。省略か [] で既定に戻す")] = None,
) -> dict:
    """Draw an expression curve of a voice part in OpenUtau through [tick, value] points (straight lines; values
    clamped to the range), or reset it to default when points is empty. Dynamics (dyn), DiffSinger tension (tenc),
    breathiness (brec), gender (genc), voicing (voic), pitch deviation (pitd, cents). One undo step. Per-note values
    use set_note_expression. Returns the curve. / パートの表情カーブを [ティック, 値] の点で描きます。points が空なら既定に
    戻します。音符ごとの値は set_note_expression。"""
    if not points:
        return bridge.call("curve.clear", part=part, abbr=abbr)
    return bridge.call("curve.set", part=part, abbr=abbr, points=points)


@_tool("List phonemes", read_only=True, idempotent=True)
def list_phonemes(part: Part) -> dict:
    """List the phonemes OpenUtau produced for a voice part (needs the bridge): note index, phoneme index in the
    note, lyric, position, duration, phoneme, preutter/overlap ms, has_oto (false = the voicebank has no sample:
    that sound is silent or wrong). Use it to check pronunciation and before phoneme_overrides in edit_notes.
    / OpenUtau が生成した音素一覧（has_oto=false はサンプルなし）。発音の確認と音素タイミング編集の前に使います。"""
    return bridge.call("phonemes.list", part=part)


# ======================= playback & export =======================

@_tool("Playback control")
def playback(
    action: Annotated[Literal["play", "pause", "stop", "seek"], Field(
        description="play, pause, stop, or seek (move the cursor to tick). / 再生・一時停止・停止・移動")],
    tick: Annotated[int | None, Field(
        description="play: start tick (default: cursor); seek: required target tick. / 開始・移動先ティック")] = None,
    end_tick: Annotated[int | None, Field(description="play: stop at this tick. / 再生の終了ティック")] = None,
    track: Annotated[int | None, Field(description="play: only this track. / このトラックのみ再生")] = None,
) -> dict:
    """Control playback in OpenUtau on the user's speakers (needs the bridge; nothing is edited). Returns playing
    and position. To check the sound yourself, render with export_project instead.
    / OpenUtau の再生を操作します（スピーカーで再生、編集はしません）。音を確かめるなら export_project で書き出します。"""
    if action == "play":
        return bridge.call("playback.play", tick=tick, end_tick=end_tick, track=track)
    _refuse(("only work with action=\"play\"", "は action=\"play\" でのみ使えます"), end_tick=end_tick is not None, track=track is not None)
    if action == "seek":
        if tick is None:
            raise OpenUtauError("seek needs tick", "seek には tick が必要です")
        return bridge.call("playback.seek", tick=tick)
    _refuse(("only works with play or seek", "は play か seek でのみ使えます"), tick=tick is not None)
    return bridge.call(f"playback.{action}")


@_tool("Export WAV or MIDI", destructive=True, idempotent=True)
def export_project(
    path: Annotated[str, Field(
        description="Output file: .wav renders audio, .mid exports MIDI. Overwrites it. / 出力先（.wav か .mid、上書き）")],
    per_track: Annotated[bool, Field(
        description=".wav only: one WAV per track (numbered next to path) instead of the mixdown. / トラックごとに書き出す")] = False,
) -> dict:
    """Render the project open in OpenUtau to a file (needs the bridge): .wav = audio mixdown, or one WAV per track
    with per_track=true (can take minutes); .mid = MIDI. Overwrites existing files. Returns path(s) and bytes. For a
    UTAU .ust use convert_ust. / OpenUtau のプロジェクトを書き出します：.wav は音声（per_track=true でトラックごと、数分
    かかることあり）、.mid は MIDI。既存ファイルは上書き。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".wav":
        return bridge.call("export.wav", timeout=1800, path=os.path.abspath(path), per_track=per_track)
    if ext in (".mid", ".midi"):
        _refuse(("only works for .wav", "は .wav でのみ使えます"), per_track=per_track)
        return bridge.call("export.midi", path=os.path.abspath(path))
    raise OpenUtauError("path must end with .wav or .mid", "path は .wav か .mid で終わる必要があります")


@_tool("Convert UTAU .ust", destructive=True)
def convert_ust(
    source: Annotated[str, Field(description="A .ust to import, or a .ustx to export from. / 変換元（.ust か .ustx）")],
    destination: Annotated[str, Field(description="The new .ustx (import) or .ust (export). / 変換先（.ustx か .ust）")],
    singer: Annotated[str | None, Field(description="Import only: voicebank id or name for the track. / 取り込み時の音源")] = None,
    phonemizer: Annotated[str | None, Field(description="Import only: phonemizer (default: the voicebank's). / 取り込み時の音素化器")] = None,
    part: Annotated[int | None, Field(description="Export only: voice part to write (default 0). / 書き出すボイスパート")] = None,
    encoding: Annotated[str | None, Field(
        description='Export only: "shift_jis" (default, what UTAU reads) or "utf-8". / 書き出しの文字コード')] = None,
    overwrite: Annotated[bool, Field(description="Replace destination if it exists. / 既存ファイルを置き換える")] = False,
) -> dict:
    """Convert between classic UTAU .ust and .ustx files (no OpenUtau needed), keeping vibrato (VBR) and Mode2 pitch
    (PBS/PBW/PBY/PBM). .ust to .ustx: reads Shift_JIS unless a Charset= line says otherwise; import the .ust itself,
    not a MIDI made from it. .ustx to .ust: one voice part, gaps become R rests. Refuses to overwrite unless
    overwrite=true. Returns the new file's summary (import) or path and blocks (export).
    / UTAU の .ust と .ustx を相互変換します（ビブラートとピッチ点も保持）。.ust→.ustx は取り込み、.ustx→.ust は1パートを
    書き出し（隙間は休符 R）。overwrite=true でない限り上書きしません。"""
    source, destination = os.path.abspath(source), os.path.abspath(destination)
    if os.path.exists(destination) and not overwrite:
        raise OpenUtauError(f"{destination} exists; pass overwrite=true", f"{destination} は既に存在します。overwrite=true を指定してください")
    if source.lower().endswith(".ust"):
        _refuse(("only work when exporting from .ustx", "は .ustx からの書き出しでのみ使えます"), part=part, encoding=encoding)
        if not destination.lower().endswith(".ustx"):
            raise OpenUtauError("Import destination must end with .ustx", "取り込み先は .ustx で終わる必要があります")
        sid, ph = _singer(singer, phonemizer)
        project = ust.to_ustx(source, sid, ph)
        ustx.save(project, destination)
        return ustx.summary(project, destination)
    if source.lower().endswith(".ustx"):
        _refuse(("only work when importing a .ust", "は .ust の取り込みでのみ使えます"), singer=singer, phonemizer=phonemizer)
        project = ustx.load(source)
        vp = ustx.voice_part(project, part or 0)
        blocks = ust.write(destination, vp["notes"], project["tempos"][0]["bpm"], project.get("name", ""),
                           encoding or "shift_jis")
        return {"path": destination, "blocks": blocks}
    raise OpenUtauError("source must end with .ust or .ustx", "source は .ust か .ustx で終わる必要があります")


@_tool("Preview lyric split", read_only=True, idempotent=True)
def split_lyrics(
    text: Annotated[str, Field(description='Lyrics text, e.g. "きゃりーぱみゅぱみゅ" or "Hel-lo world". / 歌詞テキスト')],
    language: Language = "auto",
) -> dict:
    """Preview how text splits into one lyric per note, the same way add_melody and set_lyrics split it (Japanese:
    one mora each, ー becomes "+"; English: one word each, hyphenated syllables become "+"). Touches no project.
    Returns language, lyrics, count, warnings. / テキストが1音符ずつの歌詞にどう分割されるかを確認します（add_melody・
    set_lyrics と同じ規則）。プロジェクトは変更しません。"""
    tokens, warnings, lang = lyric_text.split_lyrics(text, language)
    return {"language": lang, "lyrics": tokens, "count": len(tokens), "warnings": warnings}


def install_plugin() -> int:
    """Copy the bundled OpenUtauMcp.Plugin.dll (single-file build) into OpenUtau's Plugins folder."""
    import shutil
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "OpenUtauMcp.Plugin.dll")
    if not os.path.isfile(src):
        print("This build has no bundled plugin DLL: build it from plugin/ (see README).")
        print("このビルドにはプラグイン DLL が入っていません。plugin/ からビルドしてください（README 参照）。")
        return 1
    if app.processes():
        print("Close OpenUtau first (it keeps the plugin DLL open), then run this again.")
        print("OpenUtau を閉じてから再実行してください（起動中は DLL を上書きできません）。")
        return 1
    dest = voicebanks.plugins_dir()
    try:
        os.makedirs(dest, exist_ok=True)
        shutil.copy2(src, dest)
    except OSError as e:
        print(f"Could not copy the plugin into {dest}: {e}. If OpenUtau is in a protected folder (e.g. Program Files), "
              "run this again as administrator, or copy the DLL there by hand.")
        print(f"{dest} にプラグインをコピーできませんでした: {e}。OpenUtau が保護されたフォルダー（Program Files など）にある場合は、"
              "管理者として再実行するか、DLL を手動でコピーしてください。")
        return 1
    print(f"Installed the bridge plugin into {dest}. Start OpenUtau to load it.")
    print(f"ブリッジプラグインを {dest} に入れました。OpenUtau を起動すると読み込まれます。")
    return 0


def main():
    import sys
    if sys.argv[1:]:
        sys.stdout.reconfigure(errors="replace")  # a legacy console code page cannot print the Japanese line
        if sys.argv[1:] == ["install-plugin"]:
            raise SystemExit(install_plugin())
        print("Usage: openutau-mcp              run the MCP server (stdio; started by your MCP client)")
        print("       openutau-mcp install-plugin   copy the bundled bridge plugin into OpenUtau (close OpenUtau first)")
        raise SystemExit(0 if sys.argv[1] in ("-h", "--help") else 2)
    mcp.run()


if __name__ == "__main__":
    main()
