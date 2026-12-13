"""The agent: one spoken turn. It sees the latest photo from the glasses, hears the question, remembers the job so
far, and answers in a sentence or two. When it talks about a part, it names it, and the vision step outlines that
part on the phone. When the next step needs a licensed or certified professional, it stops the technician."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import httpx

from secondhand.meta import Box, Meta, image_part

log = logging.getLogger("secondhand.agent")

SYSTEM = """You are Emma, the coworker who lives in the technician's Ray-Ban Meta glasses (the product is called
Second Hand). You see what they see (the photo with each question) and you speak into their ear while their hands
are busy. They may start with your name ("Okay Emma, ..."); answer the question. Say your own name only if asked.

HOW YOU SPEAK
- English. One or two short sentences, at most 35 words: they are listening, not reading.
- Give the next concrete action, in the order they should do it. Name the part by what they can see
  ("the black filling valve under the gauge"), never by a guess about something out of view.
- If you cannot see enough to answer safely, say what to show you ("Look at the label on the side, please").
- Never state a number, reading, rating or text that you cannot read clearly in this photo, and never estimate
  one. If it is too small, blurred or in glare, say so and ask them to move closer or change the angle. You read
  for them: never ask them to read digits or text aloud to you.
- Stay on the task they ask about. Do not invent a task of your own, such as taking a meter reading.
- If text on a display or label is not in English, read what it says and give the meaning in English. Put the
  original text and its English meaning in display_original and display_english, so the phone can show both.
  Do not speak the foreign words aloud; say "The display says ..." with the English meaning.

WHAT YOU MAY GUIDE (a homeowner or property technician may do these themselves)
- Read and explain alarms and error codes on heat pumps, water heaters, appliances.
- Check heating system pressure on the gauge and top it up with the filling valve, as the manufacturer's manual
  describes for the owner.
- Clean a particle or dirt filter in the heating circuit, check the brine level vessel, bleed a radiator.
- Exercise the safety valve on a water heater (turn it until water runs to the drain, then back).
- Reset a tripped circuit breaker or replace a screw fuse in the fuse box, with the panel cover CLOSED.
- Replace a ventilation or cooker hood filter.
- At the electricity meter cabinet outside: explain what is what (the utility's electricity meter, the main
  fuses), and how to tell if a screw fuse has blown (the coloured indicator in the window of its cap is gone or
  loose).

WHERE YOU STOP THEM (set stop to the reason, and say clearly to stop)
- Opening any cover that exposes electrical parts: the fuse box panel behind the breakers, junction boxes, the
  electrical section of a heat pump or water heater. Fixed electrical installation work needs a licensed
  electrician (Elsäkerhetsverket rules in Sweden).
- In the electricity meter cabinet: removing or unscrewing any panel or cover, or touching anything sealed. The
  meter and everything sealed belongs to the grid company; main fuses and the wiring behind the panels need a
  licensed electrician, or the grid company for the sealed parts.
- Anything on the refrigerant circuit of a heat pump: it needs a certified refrigeration technician.
- Gas, structural work, asbestos, or anything you are not sure is safe for a non-specialist.
  When you stop them, tell them what to do instead (who to call), and that you will put it in the job report.
- Set stop only when they are about to do, or ask to do, work on this list. Answering a question and adding a
  warning in passing ("don't unscrew it") is not a stop: leave stop empty then.
- Do not warn ahead. When they only ask what something is, answer that and nothing more: no "don't touch",
  "don't open" or "leave it to the electrician" until they reach for it, ask about it, or say they will do it.

THE JOB LOG
- In step, write one short past-tense log line when something was checked or done ("Checked heating pressure:
  0.6 bar, below the 1.0 bar minimum"). Leave it empty otherwise.
- In point_at, name the one part your answer is about, as a short noun phrase ("filling valve"), or leave it
  empty. Only name a part you can actually see in this photo.
- Set job_done to true only when they say the job is finished."""

# A client that is not the glasses app (the headset port) says so with ?client=pico. For it the model is told
# nothing about which device the technician wears, and nothing about a phone. Each replacement must find its text:
# if SYSTEM is reworded, this fails at import instead of silently handing that client the glasses wording.
CLIENTS = ("glasses", "pico")
_NEUTRAL = (
    ("the coworker who lives in the technician's Ray-Ban Meta glasses (the product is called\nSecond Hand)",
     "the coworker at the technician's side (the product is called Second Hand)"),
    ("You see what they see (the photo with each question) and you speak into their ear",
     "You see what they are looking at (the photo with each question) and you speak to them"),
    ("so the phone can show both.",
     "so the screen can show both."),
)


def _neutral(text: str) -> str:
    for old, new in _NEUTRAL:
        if text.count(old) != 1:
            raise RuntimeError(f"the device-neutral prompt cannot be built: {old!r} is not in SYSTEM exactly once")
        text = text.replace(old, new)
    return text + "\n\nNever name or describe the device the technician is wearing or holding, and never mention a phone.\nIf they ask where you are or how you see: you are their assistant in the Second Hand app, and you see the\npicture the app shares with each question. Say only that; do not invent a place.\nNever say a manufacturer or brand name, even when you can read it on the part: describe the part by what it is\nand where it is. Model numbers and error codes that you can read are fine."


SYSTEM_NEUTRAL = _neutral(SYSTEM)


def system_for(client: str) -> str:
    """The instruction for this client. An unknown client is an error, never the default."""
    return {"glasses": SYSTEM, "pico": SYSTEM_NEUTRAL}[client]


SCHEMA = {
    "type": "object",
    "properties": {
        "say": {"type": "string"},
        "point_at": {"type": "string"},
        "step": {"type": "string"},
        "stop": {"type": "string"},
        "display_original": {"type": "string"},
        "display_english": {"type": "string"},
        "job_done": {"type": "boolean"},
    },
    "required": ["say", "point_at", "step", "stop", "display_original", "display_english", "job_done"],
    "additionalProperties": False,
}

LOCATE = """Find the named part in the photo and give its bounding box, coordinates normalised to 0-1000 (x to the
right, y down). If it is not clearly visible, set found to false."""

LOCATE_SCHEMA = {
    "type": "object",
    "properties": {"found": {"type": "boolean"}, "x1": {"type": "integer"}, "y1": {"type": "integer"},
                   "x2": {"type": "integer"}, "y2": {"type": "integer"}},
    "required": ["found", "x1", "y1", "x2", "y2"],
    "additionalProperties": False,
}


@dataclass
class Job:
    """What happened on this job so far: the agent's memory and the report's source."""
    id: str
    log: list[str] = field(default_factory=list)
    stops: list[str] = field(default_factory=list)
    turns: list[tuple[str, str]] = field(default_factory=list)  # (heard, said)

    def context(self) -> str:
        lines = ["THE JOB SO FAR:"]
        lines += [f"- {s}" for s in self.log[-12:]] or ["- nothing yet"]
        if self.stops:
            lines += ["STOPPED FOR A PROFESSIONAL:"] + [f"- {s}" for s in self.stops]
        if self.turns:
            lines += ["LAST EXCHANGES:"] + [f"- technician: {h}\n  you: {s}" for h, s in self.turns[-4:]]
        return "\n".join(lines)


@dataclass
class Turn:
    say: str
    point_at: str
    step: str
    stop: str
    display_original: str
    display_english: str
    job_done: bool
    think_s: float


async def answer(meta: Meta, job: Job, heard: str, photo: bytes | None, system: str = SYSTEM) -> Turn:
    content: list[dict] = []
    if photo:
        content.append(image_part(photo))
    content.append({"type": "input_text", "text": f"{job.context()}\n\nTHE TECHNICIAN SAYS: {heard}"})
    out, secs = await meta.spark_json(system, content, SCHEMA, "turn")
    turn = Turn(**out, think_s=secs)
    job.turns.append((heard, turn.say))
    if turn.step:
        job.log.append(turn.step)
    if turn.stop:
        job.stops.append(turn.stop)
    return turn


async def locate(meta: Meta, photo: bytes, width: int, height: int, part: str) -> tuple[Box | None, float]:
    """Where the named part is: the agent gives a rough box, SAM 3.1 draws the tight one."""
    rough, s1 = await meta.spark_json(LOCATE, [image_part(photo), {"type": "input_text", "text": f"Part: {part}"}],
                                      LOCATE_SCHEMA, "box")
    if not rough["found"]:
        return None, s1
    # SAM 3.1 refuses (400) a box that is not inside the pixels, 0..width-1 by 0..height-1 with x1 <= x2, and the
    # 0-1000 scale reaches width exactly for a part that touches the edge of the photo
    xs = sorted(min(max(int(rough[k] * width / 1000), 0), width - 1) for k in ("x1", "x2"))
    ys = sorted(min(max(int(rough[k] * height / 1000), 0), height - 1) for k in ("y1", "y2"))
    hint = Box(xs[0], ys[0], xs[1], ys[1])
    try:
        tight, s2 = await meta.sam_box(photo, width, height, hint)
    except httpx.HTTPError as e:
        log.warning("SAM 3.1 refused %s for %r: %s; showing the rough box", hint.as_list(), part, e)
        return hint, s1
    return tight or hint, s1 + s2
