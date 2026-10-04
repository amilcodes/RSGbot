"""The fact-formula evaluator and the shared calculator plumbing."""

import math

import numpy as np
import pytest
from pydantic import BaseModel

from rsg.calculators.base import REGISTRY, FactReader, _jsonable, calculator, compact, inline_refs, quantile_from_cdf
from rsg.calculators.formula import FormulaError, compile_formula, evaluate_formula
from rsg.calculators.pending import PENDING_FACTS
from rsg.core.knowledge import Calculator, CalcResult


# --- formula -----------------------------------------------------------------------------------------------------------


def test_core_fact_formulas_evaluate(facts):
    f = compile_formula(facts.value("explosion.formula").value)
    out = f.evaluate({"d": 2.0, "P": 5.0, "exposure": 1.0})
    assert out["impact"] == pytest.approx(0.8)
    assert out["damage"] == pytest.approx(51.4)
    assert out["result"] == out["damage"]
    assert f.free_names == {"d", "P", "exposure"}
    easy = compile_formula(facts.value("difficulty.easy_mob_damage_rule").value)
    assert easy(D=51.4) == pytest.approx(26.7)
    assert easy(D=1.0) == 1.0  # min(D, D/2 + 1)
    assert evaluate_formula(facts.value("fall.damage_formula").value, d=10.7) == 7.0
    assert evaluate_formula(facts.value("dragon.perch_probability").value, c=0) == pytest.approx(1 / 3)


def test_implicit_multiplication_and_power():
    assert evaluate_formula("2P + 3(x)", P=2.0, x=1.0) == 7.0
    assert evaluate_formula("2^3") == 8.0
    assert evaluate_formula("(1)(2)") == 2.0
    assert evaluate_formula("x2 * 2", x2=3.0) == 6.0  # a digit inside a name is not split
    assert evaluate_formula("-x + +y", x=1.0, y=4.0) == 3.0


def test_function_override_is_limited_to_known_functions():
    f = compile_formula("floor(d - 3)")
    assert f.evaluate({"d": 4.5})["result"] == 1.0
    assert f.evaluate({"d": 4.5}, functions={"floor": math.ceil})["result"] == 2.0
    with pytest.raises(FormulaError):
        f.evaluate({"d": 1.0}, functions={"system": print})


@pytest.mark.parametrize(
    "text",
    [
        "__import__('os')",
        "x.real",
        "a[0]",
        "lambda: 1",
        "x < 3",
        "'text'",
        "open('f')",
        "min(x, key=y)",
        "x if y else z",
        "1 % 2",
        "",
        "(",
    ],
)
def test_unsafe_or_invalid_formulas_are_refused(text):
    with pytest.raises(FormulaError):
        compile_formula(text)


def test_unbound_name_and_division_by_zero():
    with pytest.raises(FormulaError, match="unbound"):
        evaluate_formula("x + y", x=1.0)
    with pytest.raises(FormulaError, match="division by zero"):
        evaluate_formula("1/(3 + c)", c=-3.0)


# --- fact reader ---------------------------------------------------------------------------------------------------------


def test_fact_reader_records_used_conservative_and_pending(facts):
    r = FactReader(facts)
    assert r.num("enderman.pearl_drop_chance") == 0.5
    r.value("stronghold.first_ring_radius")  # conflicting -> conservative value
    assert r.pending_num("end_portal.frame_count") == 12
    res = r.result({"x": 1}, "closed_form", notes="hello")
    assert res.fact_ids_used == ("enderman.pearl_drop_chance", "stronghold.first_ring_radius")
    assert "conservative values used" in res.notes and "stronghold.first_ring_radius" in res.notes
    assert "end_portal.frame_count=12 (mechanic)" in res.notes
    assert res.notes.startswith("hello")


def test_pending_prefers_the_fact_base_when_present(facts):
    from rsg.core.knowledge import Fact, FactBase

    extra = Fact(
        id="end_portal.frame_count",
        title="frames",
        value=13,
        version="1.16.1",
        source_url="https://example.org/frames",
        status="cited",
    )
    fb = FactBase([facts.get(i) for i in facts.ids()] + [extra])
    r = FactReader(fb)
    assert r.pending_num("end_portal.frame_count") == 13
    assert r.pending_used == ()
    assert r.used == ("end_portal.frame_count",)


def test_pending_unknown_id_and_type_errors(facts):
    r = FactReader(facts)
    with pytest.raises(KeyError):
        r.pending("no.such_fact")
    with pytest.raises(TypeError):
        r.num("explosion.formula")
    with pytest.raises(TypeError):
        r.pair("dragon.health")
    with pytest.raises(TypeError):
        r.mapping("dragon.health")
    with pytest.raises(TypeError):
        r.text("dragon.health")


def test_pending_facts_are_lint_clean_fact_candidates():
    from rsg.core.knowledge import lint_fact_dict

    for p in PENDING_FACTS.values():
        d = {
            "id": p.id,
            "title": p.note[:60],
            "value": p.value,
            "unit": p.unit,
            "version": "1.16.1",
            "source_url": p.source_url,
            "status": "cited" if p.kind == "mechanic" else "untested",
            "notes": p.note,
        }
        assert lint_fact_dict(d) == [], p.id


def test_pending_ids_do_not_shadow_core_facts(facts):
    clash = [i for i in PENDING_FACTS if i in facts]
    assert clash == [], "a core fact now exists; drop the local default"


# --- registry & helpers --------------------------------------------------------------------------------------------------


def test_registry_specs_satisfy_the_core_calculator_protocol():
    import rsg.calculators.tools  # noqa: F401  (registers everything)

    assert len(REGISTRY) >= 25
    for spec in REGISTRY.values():
        assert isinstance(spec, Calculator)
        assert spec.description and len(spec.description) > 40


def test_calculator_decorator_rules():
    with pytest.raises(ValueError):
        calculator("Bad.Name", "x")
    with pytest.raises(ValueError):
        calculator("kills_for_drops", "duplicate")(lambda facts: None)  # type: ignore[arg-type]

    def positional(facts, x):  # pragma: no cover - never called
        raise AssertionError

    with pytest.raises(TypeError):
        calculator("zz_positional_param", "x")(positional)

    def no_facts(*, x: int = 1):  # pragma: no cover
        raise AssertionError

    with pytest.raises(TypeError):
        calculator("zz_no_facts_param", "x")(no_facts)  # type: ignore[arg-type]
    assert "zz_positional_param" not in REGISTRY and "zz_no_facts_param" not in REGISTRY


def test_inline_refs_removes_defs_and_titles():
    class Inner(BaseModel):
        a: int

    class Outer(BaseModel):
        inner: Inner
        many: list[Inner]

    s = inline_refs(Outer.model_json_schema())
    text = repr(s)
    assert "$ref" not in text and "$defs" not in text and "'title'" not in text
    assert s["properties"]["inner"]["properties"]["a"]["type"] == "integer"
    assert s["additionalProperties"] is False


def test_jsonable_and_quantile_helpers():
    raw = {"a": np.float64(0.123456789), "b": np.arange(3), "c": (1, 2), "d": math.inf, "e": math.nan, 3: True}
    assert _jsonable(raw) == {"a": 0.123456789, "b": [0, 1, 2], "c": [1, 2], "d": "inf", "e": None, "3": True}
    assert compact(raw)["a"] == 0.123457
    assert compact({"big": 12345678.9})["big"] == 12345678.9
    assert quantile_from_cdf([0.1, 0.5, 0.9], 0.5) == 2
    assert quantile_from_cdf([0.1, 0.5, 0.9], 0.95) is None
    assert isinstance(CalcResult(value=1, fact_ids_used=(), method="lookup"), CalcResult)
