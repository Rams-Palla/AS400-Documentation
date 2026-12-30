from pathlib import Path

from app.calculations import calculation_sites, declared_numeric, published_notes, verified_example, verified_sites
from app.developer import result_sites
from app.discovery import discover
from app.source_evidence import SourceEvidence


def test_benchmark_keeps_queueing_and_issuance_formulas_and_guard_order_distinct():
    raw = (Path(__file__).resolve().parent / "fixtures" / "AS400_CLMAPP_Synthetic_Source.zip").read_bytes()
    source = SourceEvidence(raw, discover(raw))
    definitions = {
        "CLMPAYQ": (("amt+pend+paid", 28, 29), ("amt+pend+paid>reserve", "amt+pend+paid>net")),
        "CLMPAYI": (("paid+amt", 23, 24), ("paid+amt>reserve", "paid+amt>net")),
    }
    for member, ((expression, first, last), guards) in definitions.items():
        path, = source.members[member.lower()]
        lines = source.lines(path)
        kind = source.paths[path]["kind"]
        candidates = calculation_sites(path, kind, lines)
        matched = verified_sites(candidates, [expression], [(first, last)])
        assert [row["line"] for row in matched] == [first, last]
        assert not verified_sites(candidates, ["amt+paid+1"], [(first, last)])
        outcomes = [row for row in result_sites(path, lines, kind) if first <= row["line"] <= last]
        assert [row["condition"] for row in outcomes] == list(guards)
        assert [row["code"] for row in outcomes] == ["NORESERVE", "ASSESSCAP"]


def test_ibmi_candidates_exclude_counters_and_identify_distinct_reporting_expressions():
    rpg = ["**free", "ix += 1;", "stamp=%date(value:*iso0);", "subtotal=base*factor;",
           "amount=%dec(raw:9:2)/100;", "if subtotal+balance>=limit;", "endif;"]
    sites = calculation_sites("LIB/RPG", "RPGLE", rpg)
    assert [(site["line"], site["expression"]) for site in sites] == [
        (4, "base*factor"), (5, "%dec(raw:9:2)/100"), (6, "subtotal+balance")]
    cobol = calculation_sites("LIB/COBOL", "COBOL", ["       COMPUTE REMAINING = TOTAL - HELD."])
    assert cobol[0]["expression"] == "TOTAL - HELD"
    fixed = calculation_sites("LIB/FIXED", "RPG", ["     C                   MULT      RATE          TOTAL"])
    assert fixed[0]["category"] == "fixed-format RPG arithmetic"
    sql = calculation_sites("LIB/VIEWS", "Db2 SQL", [
        "CREATE VIEW R AS", "SELECT CATEGORY,",
        " S.GROSS-S.PAID AS OPENAMOUNT,", " SUM(S.PAID) AS TOTAL FROM T S GROUP BY CATEGORY;"])
    assert [(site["line"], site["expression"]) for site in sql] == [
        (3, "S.GROSS-S.PAID"), (4, "SUM(S.PAID)")]
    limits = calculation_sites("LIB/LIMIT", "RPGLE", [
        "**free", "dcl-s value packed(9:2);", "dcl-s limit packed(9:2);",
        "if %abs(value)>limit;", "if value>9999.99;", "if value>0;"])
    assert [(site["line"], site["expression"]) for site in limits] == [(4, "%abs(value)"), (5, "value>9999.99")]


def test_worked_example_is_checked_with_decimal_arithmetic_and_verified_formula():
    example = {"expression": "amount+pending+paid", "values": [
        {"variable": "amount", "value": "1.20"}, {"variable": "pending", "value": "2.30"},
        {"variable": "paid", "value": "3.45"}], "result": "6.95"}
    assert verified_example(example, [example["expression"]]) == example
    assert verified_example({**example, "result": "6.96"}, [example["expression"]]) is None
    assert verified_example(example, ["amount+paid"]) is None
    assert verified_example({**example, "expression": "amount()"}, ["amount()"]) is None
    absolute = {"expression": "%abs(amount)", "values": [{"variable": "amount", "value": "-120.50"}],
                "result": "120.50"}
    assert verified_example(absolute, [absolute["expression"]]) == absolute


def test_numeric_declarations_preserve_precision_scale_and_cobol_sign():
    rpg = dict(declared_numeric(["dcl-s gross packed(13:2); dcl-s cents zoned(9:0);"], "RPGLE"))
    assert rpg["gross"] == {"line": 1, "type": "PACKED", "precision": 13, "scale": 2}
    assert rpg["cents"] == {"line": 1, "type": "ZONED", "precision": 9, "scale": 0}
    cobol = dict(declared_numeric(["       01 NET-AMOUNT PIC S9(11)V99 COMP-3."], "Copybook"))
    assert cobol["net-amount"] == {"line": 1, "type": "PIC S9(11)V99 COMP-3",
                                  "precision": 13, "scale": 2, "signed": True}
    qualified = {"sites": ["source-1"], "missing_detail": []}
    duplicate = {"sites": ["source-1"], "missing_detail": ["formula"]}
    pending = {"sites": ["source-2"], "missing_detail": ["formula"]}
    assert published_notes([qualified, duplicate, pending]) == [qualified, pending]
