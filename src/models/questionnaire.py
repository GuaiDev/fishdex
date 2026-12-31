"""The signup questionnaire: a versioned list of questions and the rules for an answer.

The questions themselves are data (`data/questionnaire/questions.json`), not code, so a
change of wording or a new pair replaces a file and changes no logic. Two parts:

  * **capabilities** (what an angler can do): where they start, how they fish, how they
    travel, how far and how long. Every one has Unknown as a real answer, distinct from
    "no". Capabilities are stated facts; nothing here is mapped to a style value.
  * **preferences** (what makes an outing worthwhile): this-or-that pairs. A pair offers
    its two options plus Both and Not sure. Each pair names the one profile dimension it
    speaks to and how an answer maps onto it (see `QuestionSet.declared_seeds`).

Every question is required: a set of answers is accepted whole or not at all, and there
is no way to leave one out. "Not sure" is an answer, not an absence.
"""

from typing import Any, Literal, Self

from pydantic import BaseModel, Field, ValidationError, model_validator

from src.jurisdictions.geo import jurisdiction_for_coords
from src.models.jurisdiction import JurisdictionCode
from src.models.profile import Location

# A pair is answered with one of these. "a" and "b" are the two options; the other two
# are fixed so every pair offers the same escape hatches in the same words.
PAIR_OPTION_IDS: tuple[str, str] = ("a", "b")
PAIR_BOTH = "both"
PAIR_NOT_SURE = "not_sure"
PAIR_ANSWERS: frozenset[str] = frozenset((*PAIR_OPTION_IDS, PAIR_BOTH, PAIR_NOT_SURE))

# The most declared weight the whole questionnaire may put on one profile dimension. A
# clear A/B answer is worth `PairMapping.weight` (4 by default), so one pair never reaches
# the cap, but a later set with several pairs on one dimension cannot stack past it.
DIMENSION_WEIGHT_CAP = 6.0

# The starting area is rounded to about a kilometre: it anchors the map and the coach,
# it is not a street address and need not be where the person lives.
HOME_PRECISION_DIGITS = 2
DEFAULT_HOME_NAME = "My starting area"


class OptionImage(BaseModel):
    """A photo for a card. All four fields are required: no uncredited or undescribed image."""

    src: str = Field(min_length=1)
    alt: str = Field(min_length=1)
    credit: str = Field(min_length=1)
    license: str = Field(min_length=1)


class QuestionOption(BaseModel):
    value: str = Field(min_length=1)
    label: str = Field(min_length=1)
    unknown: bool = False
    """This option is the "not sure yet" answer. It is a first-class answer, kept apart
    from "no", and in a multi-choice question it cannot be combined with another option."""
    image: OptionImage | None = None


class PairMapping(BaseModel):
    """How a pair's answer becomes a declared starting value for one profile dimension."""

    dimension: str = Field(pattern=r"^[a-z][a-z_]*(:[a-z_]+)?$")
    """A profile key a declared value may be written to (orientation, signal:explore, ...)."""
    a_value: float = Field(ge=0.0, le=1.0)
    b_value: float = Field(ge=0.0, le=1.0)
    weight: float = Field(default=4.0, gt=0.0, le=DIMENSION_WEIGHT_CAP)
    """What a clear A or B answer is worth, in sessions of evidence."""
    both_value: float | None = Field(default=None, ge=0.0, le=1.0)
    both_weight: float = Field(default=1.0, gt=0.0, le=DIMENSION_WEIGHT_CAP)
    """"Both" seeds `both_value` at `both_weight`, or seeds nothing when `both_value` is None.
    Where Both does not mean the midpoint (a size or small-fish interest is not a point
    between two ends), it seeds nothing and the raw answer is kept."""


class Question(BaseModel):
    """One question. `id` is the key its answer is stored under."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    section: Literal["capabilities", "preferences"]
    kind: Literal["choice", "multi_choice", "home", "pair"]
    title: str = Field(min_length=1, max_length=40)
    """A short name for the summary step ("How you get there")."""
    prompt: str = Field(min_length=1)
    why: str | None = None
    """One plain sentence on why the app asks, shown under the prompt."""
    presentation: Literal["words", "photo"] = "words"
    """"photo": a vibes-based pair whose cards take a credited photo when one is supplied
    and fall back to words when not. "words": the meaning cannot be carried by a picture."""
    options: list[QuestionOption] = Field(default_factory=list)
    pair: PairMapping | None = None

    @model_validator(mode="after")
    def _shape_fits_kind(self) -> Self:
        values = [o.value for o in self.options]
        if len(set(values)) != len(values):
            raise ValueError(f"question '{self.id}' repeats an option value")
        if self.kind == "home":
            if self.options or self.pair:
                raise ValueError("a home question takes no options and no pair mapping")
            return self
        if self.kind == "pair":
            if self.section != "preferences" or self.pair is None:
                raise ValueError(f"pair '{self.id}' is a preference and needs a pair mapping")
            if tuple(values) != PAIR_OPTION_IDS:
                raise ValueError(f"pair '{self.id}' needs exactly two options, 'a' then 'b'")
            if any(o.unknown for o in self.options):
                raise ValueError(f"pair '{self.id}' has Not sure built in; do not add an option")
            return self
        if self.pair is not None or self.presentation != "words":
            raise ValueError(f"only a pair takes a mapping or photo cards ('{self.id}')")
        if len(values) < 2:
            raise ValueError(f"question '{self.id}' needs at least two options")
        unknowns = sum(o.unknown for o in self.options)
        if unknowns > 1:
            raise ValueError(f"question '{self.id}' has more than one Not sure option")
        if self.section == "capabilities" and unknowns != 1:
            raise ValueError(f"capability '{self.id}' must offer Unknown as an answer")
        return self


class AnswerError(ValueError):
    """The answers do not satisfy the question set. `problems` maps question id to why."""

    def __init__(self, problems: dict[str, str]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{k}: {v}" for k, v in problems.items()))


class QuestionSet(BaseModel):
    version: str = Field(min_length=1)
    questions: list[Question] = Field(min_length=1)

    @model_validator(mode="after")
    def _ids_unique_one_home(self) -> Self:
        ids = [q.id for q in self.questions]
        if len(set(ids)) != len(ids):
            raise ValueError("question ids must be unique")
        if sum(q.kind == "home" for q in self.questions) > 1:
            raise ValueError("a question set can ask for home at most once")
        return self

    def validate_answers(self, answers: object) -> dict[str, Any]:
        """The cleaned answers, keyed by question id, or AnswerError naming every problem.

        All questions are required and unknown keys are refused, so a partial or
        padded submission never reaches storage.
        """
        if not isinstance(answers, dict):
            raise AnswerError({"answers": "must be an object keyed by question id"})
        problems: dict[str, str] = {}
        clean: dict[str, Any] = {}
        known = {q.id for q in self.questions}
        for key in answers:
            if key not in known:
                problems[str(key)] = "not a question in this questionnaire"
        for q in self.questions:
            if q.id not in answers or answers[q.id] in (None, "", [], {}):
                problems[q.id] = "required"
                continue
            try:
                clean[q.id] = _clean_answer(q, answers[q.id])
            except ValueError as e:
                problems[q.id] = str(e)
        if problems:
            raise AnswerError(problems)
        return clean

    def validate_presented_order(self, raw: object) -> dict[str, list[str]]:
        """The left-to-right order each this-or-that pair was shown in, or AnswerError.

        `{question id: ["a", "b"] | ["b", "a"]}`, for pairs only, and only the ones the
        client displayed (a pair left out is simply not recorded). It is kept next to the
        answer so a lean toward the left card can be audited later; it never changes what
        an answer means, and the same strictness applies as to answers: a malformed order
        is refused, not dropped, so it cannot silently stop being recorded.
        """
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            raise AnswerError({"presented_order": "must be an object keyed by question id"})
        pairs = {q.id for q in self.questions if q.kind == "pair"}
        problems: dict[str, str] = {}
        clean: dict[str, list[str]] = {}
        for key, order in raw.items():
            if key not in pairs:
                problems[str(key)] = "not a this-or-that question in this questionnaire"
            elif (
                not isinstance(order, list)
                or len(order) != len(PAIR_OPTION_IDS)
                or set(map(str, order)) != set(PAIR_OPTION_IDS)
            ):
                problems[key] = 'must be ["a", "b"] or ["b", "a"]'
            else:
                clean[key] = [str(v) for v in order]
        if problems:
            raise AnswerError({f"presented_order.{k}": v for k, v in problems.items()})
        return clean

    def usable_answers(self, answers: object) -> dict[str, Any]:
        """The answers that still fit this question set, for showing back to a person.

        A stored answer to a question that was since reworded, removed or given other
        options is left out rather than guessed at, so the settings screen asks it again.
        """
        if not isinstance(answers, dict):
            return {}
        usable: dict[str, Any] = {}
        for q in self.questions:
            if q.id in answers:
                try:
                    usable[q.id] = _clean_answer(q, answers[q.id])
                except ValueError:
                    continue
        return usable

    def home_question(self) -> Question | None:
        return next((q for q in self.questions if q.kind == "home"), None)

    def home_answer(self, clean: dict[str, Any]) -> Location | None:
        """The Location from the home question's cleaned answer; None when the set asks
        for none or the person answered that they are not sure."""
        q = self.home_question()
        if q is None or clean[q.id].get("unknown"):
            return None
        h = clean[q.id]
        return Location(name=h["name"], lat=h["lat"], lng=h["lng"])

    def home_jurisdiction(self, clean: dict[str, Any]) -> str | None:
        q = self.home_question()
        if q is None or clean[q.id].get("unknown"):
            return None
        return clean[q.id]["jurisdiction"]

    def declared_seeds(self, clean: dict[str, Any]) -> dict[str, tuple[float, float] | None]:
        """What the pair answers say about each profile dimension: `{key: (value, weight)}`,
        or `{key: None}` when the answers leave that dimension unseeded.

        A clear A or B is the pair's `a_value`/`b_value` at its `weight`. Both seeds the
        pair's `both_value` at `both_weight` where it has one, and nothing otherwise. Not
        sure seeds nothing. Several pairs on one dimension combine as a weighted mean, and
        their weights stop at `DIMENSION_WEIGHT_CAP` for the entire questionnaire, so the
        cap holds however many pairs or edits there are. Every dimension a pair speaks to
        appears in the result, so a caller can clear a seed the answers no longer support.
        """
        pairs = [(q.id, q.pair) for q in self.questions if q.kind == "pair" and q.pair]
        parts: dict[str, list[tuple[float, float]]] = {m.dimension: [] for _, m in pairs}
        for qid, m in pairs:
            answer = clean[qid]
            if answer == "a":
                parts[m.dimension].append((m.a_value, m.weight))
            elif answer == "b":
                parts[m.dimension].append((m.b_value, m.weight))
            elif answer == PAIR_BOTH and m.both_value is not None:
                parts[m.dimension].append((m.both_value, m.both_weight))
        seeds: dict[str, tuple[float, float] | None] = {}
        for dimension, contributions in parts.items():
            total = sum(w for _, w in contributions)
            if total <= 0:
                seeds[dimension] = None
                continue
            value = sum(v * w for v, w in contributions) / total
            seeds[dimension] = (round(value, 4), round(min(total, DIMENSION_WEIGHT_CAP), 4))
        return seeds


class _HomeAnswer(BaseModel):
    name: str = Field(default=DEFAULT_HOME_NAME, min_length=1, max_length=120)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    jurisdiction: str | None = None
    """Accepted so a stored answer cleans again, and ignored: it is always read from the point."""
    model_config = {"extra": "forbid"}


class _UnknownHome(BaseModel):
    unknown: Literal[True]
    model_config = {"extra": "forbid"}


def _jurisdiction_of(lat: float, lng: float) -> JurisdictionCode | None:
    """The jurisdiction a point falls in, or None where no registered region covers it.

    The person never types a code: it is read from the point. A point outside every
    registered region keeps its place but no jurisdiction, so the app shows what it can
    say anywhere and nothing regional, rather than a guess.
    """
    code = jurisdiction_for_coords(lat, lng)
    return None if code == "UNKNOWN" else code


def _clean_answer(q: Question, raw: Any) -> Any:
    if q.kind == "home":
        if isinstance(raw, dict) and raw.get("unknown") is not None:
            try:
                _UnknownHome.model_validate(raw)
            except ValidationError as e:
                raise ValueError("home is either a place or {unknown: true}") from e
            return {"unknown": True}
        try:
            home = _HomeAnswer.model_validate(raw)
        except ValidationError as e:
            raise ValueError("home needs lat and lng (and optionally a name)") from e
        lat = round(home.lat, HOME_PRECISION_DIGITS)
        lng = round(home.lng, HOME_PRECISION_DIGITS)
        return {
            "name": home.name.strip() or DEFAULT_HOME_NAME,
            "lat": lat,
            "lng": lng,
            "jurisdiction": _jurisdiction_of(lat, lng),
        }
    if q.kind == "pair":
        if not isinstance(raw, str) or raw not in PAIR_ANSWERS:
            raise ValueError("must be a, b, both or not_sure")
        return raw
    allowed = {o.value for o in q.options}
    if q.kind == "choice":
        if not isinstance(raw, str) or raw not in allowed:
            raise ValueError("not one of the offered options")
        return raw
    if (
        not isinstance(raw, list)
        or not raw
        or len(set(map(str, raw))) != len(raw)
        or not all(isinstance(v, str) and v in allowed for v in raw)
    ):
        raise ValueError("must be a list of distinct offered options")
    unknown = {o.value for o in q.options if o.unknown}
    if len(raw) > 1 and unknown & set(raw):
        raise ValueError("Not sure cannot be combined with another option")
    return list(raw)
