"""Exact DBU, boundary compilation, CP-SAT and geometric sampling regressions."""
from __future__ import annotations

import copy
import itertools
import json
import operator
import tempfile
import unittest
from fractions import Fraction
from ortools.sat.python import cp_model
from pathlib import Path
from scalepattern.artifact_io import schema_validate
from scalepattern.config.pdk_identity import STAGE3_PLAN_SCHEMA
from scalepattern.solver.ssp_validation import validate_ssp_geometry
from scalepattern.solver import solver as solver_module
from scalepattern.solver.boundary import plan_boundary_cases
from scalepattern.solver.config import SolveConfig
from scalepattern.solver.evaluator import constraint_satisfied_exact, evaluate_solution
from scalepattern.solver.geometry import (
    active_coordinate_indices,
    geometry_signature,
    loop_area_dbu2,
    materialize_layers_dbu,
    measure_constraint_dbu,
)
from scalepattern.solver.sampling import sample_gap_targets, sampling_seed
from scalepattern.solver.solver import (
    InternalSolverError,
    SOLVE_RESULT_SCHEMA_PATH,
    build_cp_sat_model,
    solve_plan,
)
from scalepattern.solver.units import (
    DbuUnrepresentable,
    compile_constraint_comparison,
    compile_discrete_boundary,
    compile_integer_comparison,
    threshold_to_grid_fraction,
    threshold_to_nm_fraction,
)
from unittest.mock import patch


INT_TOO_LARGE = 4_000_000_000


def line_constraint(
    *,
    identifier: str = "width",
    op: str = ">=",
    value: object = 3,
    units: str = "nm",
    left: int = 10,
    right: int = 20,
) -> dict:
    return {
        "id": identifier,
        "kind": "line_distance",
        "axis": "H",
        "coord_a": {"axis": "x", "pos": left},
        "coord_b": {"axis": "x", "pos": right},
        "op_literal": op,
        "threshold_literal": {"value": value, "units": units},
    }


def simple_plan() -> dict:
    return {
        "schema": STAGE3_PLAN_SCHEMA,
        "pdk": "ASAP",
        "global_id": 1,
        "Rule ID": "TEST.W.1",
        "_rule_type": "W",
        "source_rule": {
            "Description": "exact width",
            "Operator": ">=",
            "Value": "3",
            "Units": "nm",
            "source": "unit",
        },
        "grid_size": 128,
        "status": "LLM_PLANNED",
        "unsupported": None,
        "candidates": [
            {
                "topology": {
                    "layers": {
                        "AA": {
                            "components": [
                                {
                                    "id": "AA_c0",
                                    "rects": [
                                        {"id": "AA_c0_r0", "rc": [5, 25, 10, 20]}
                                    ],
                                }
                            ]
                        }
                    }
                },
                "support_constraints": [],
                "pass_constraints": [line_constraint(op=">=", value=3)],
                "violation_constraints": [line_constraint(op="<", value=3)],
                "notes": [],
            }
        ],
    }


def fast_config(**overrides) -> SolveConfig:
    # Integer-boundary fixtures intentionally use a stable 1 nm grid; tests of
    # the production default construct SolveConfig() directly.
    values = {
        "target_dbu_nm": "1",
        "feasibility_time_limit_s": 2,
        "boundary_time_limit_s": 2,
        "compact_time_limit_s": 2,
        "wide_time_limit_s": 2,
        "tall_time_limit_s": 2,
        "max_horizon_dbu": 128,
    }
    values.update(overrides)
    return SolveConfig(**values)


def first_boundary_case(result: dict, polarity: str = "pass") -> dict:
    return result["candidates"][0]["polarities"][polarity]["boundary_cases"][0]


class ExactUnitsTests(unittest.TestCase):
    def test_global_default_is_half_nm_and_explicit_profiles_are_exact(self) -> None:
        self.assertEqual(SolveConfig().target_dbu_nm, "0.5")
        self.assertEqual(SolveConfig().target_dbu_fraction, Fraction(1, 2))
        self.assertEqual(SolveConfig(target_dbu_nm="1").target_dbu_nm, "1")
        self.assertEqual(
            SolveConfig(target_dbu_nm="1").target_dbu_fraction, Fraction(1)
        )
        self.assertEqual(SolveConfig(target_dbu_nm="0.1").target_dbu_nm, "0.1")
        self.assertEqual(
            SolveConfig(target_dbu_nm="0.1").target_dbu_fraction, Fraction(1, 10)
        )

    def test_exact_unit_conversion(self) -> None:
        nm = line_constraint(value="50", units="nm")
        um = line_constraint(value="0.05", units="um")
        self.assertEqual(threshold_to_nm_fraction(nm), Fraction(50))
        self.assertEqual(threshold_to_nm_fraction(um), Fraction(50))
        self.assertEqual(threshold_to_grid_fraction(um, "0.1"), Fraction(500))

    def test_all_operator_lowering(self) -> None:
        q = Fraction(7, 2)
        expected = {
            "<": ("<=", 3, False, False),
            "<=": ("<=", 3, False, False),
            ">": (">=", 4, False, False),
            ">=": (">=", 4, False, False),
            "==": ("==", 3, False, True),
            "!=": ("!=", None, True, False),
        }
        for op, result in expected.items():
            compiled = compile_integer_comparison(op, q)
            self.assertEqual(
                (compiled.operator, compiled.bound, compiled.tautology, compiled.impossible),
                result,
            )

    def test_off_grid_equality_and_inequality(self) -> None:
        equality = line_constraint(op="==", value="0.5")
        with self.assertRaises(DbuUnrepresentable):
            compile_constraint_comparison(equality, "1")
        default_comparison = compile_constraint_comparison(
            equality, SolveConfig().target_dbu_nm
        )
        self.assertEqual(
            (default_comparison.operator, default_comparison.bound), ("==", 1)
        )
        inequality = line_constraint(op="!=", value="0.5")
        self.assertTrue(compile_constraint_comparison(inequality, "1").tautology)


class IntegerGeometryTests(unittest.TestCase):
    def test_active_coordinates_exclude_opposite_polarity(self) -> None:
        candidate = simple_plan()["candidates"][0]
        candidate["violation_constraints"] = [
            line_constraint(op="<", left=70, right=90)
        ]
        active = active_coordinate_indices(candidate, "pass")
        self.assertNotIn(70, active["x"])
        self.assertNotIn(90, active["x"])
        self.assertEqual(active["x"], (10, 20))

    def test_area_hole_and_orientation(self) -> None:
        coordinates = {
            "x": {0: 0, 2: 2, 4: 4, 10: 10},
            "y": {0: 0, 2: 2, 8: 8, 10: 10},
        }
        outer = [[0, 0], [0, 10], [10, 10], [10, 0]]
        hole = [[2, 2], [2, 4], [8, 4], [8, 2]]
        self.assertEqual(loop_area_dbu2(outer, coordinates), 100)
        self.assertEqual(loop_area_dbu2(list(reversed(outer)), coordinates), 100)
        constraint = {
            "id": "area",
            "kind": "orthogonal_region_area",
            "outer": outer,
            "holes": [hole],
            "op_literal": "==",
            "threshold_literal": {"value": 88, "units": "nm^2"},
        }
        self.assertEqual(measure_constraint_dbu(constraint, coordinates), 88)

    def test_materialization_and_signature_are_canonical(self) -> None:
        candidate = simple_plan()["candidates"][0]
        coordinates = {"x": {10: 0, 20: 3}, "y": {5: 0, 25: 4}}
        layers, bbox, _translated = materialize_layers_dbu(candidate, coordinates)
        self.assertEqual(bbox["width"], 3)
        self.assertEqual(bbox["height"], 4)
        self.assertEqual(geometry_signature(layers), geometry_signature(copy.deepcopy(layers)))


class CpSatSolverTests(unittest.TestCase):
    def test_half_nm_equality_and_not_equal_boundaries_solve_exactly(self) -> None:
        config = fast_config(target_dbu_nm="0.5")

        equality = simple_plan()
        equality_candidate = equality["candidates"][0]
        equality_candidate["pass_constraints"] = [
            line_constraint(op="==", value="0.5")
        ]
        equality_candidate["violation_constraints"] = None
        equality_result = solve_plan(equality, "half-nm-equality", config)
        equality_case = first_boundary_case(equality_result)
        equality_compact = equality_case["variants"]["compact"]
        self.assertTrue(equality_compact["stage5_eligible"])
        self.assertEqual(
            equality_case["targets"][0]["alternatives"],
            [{"side": "exact", "value_dbu": 1}],
        )
        self.assertEqual(equality_compact["measurements_dbu"][0]["value_dbu"], 1)

        not_equal = simple_plan()
        not_equal_candidate = not_equal["candidates"][0]
        not_equal_candidate["pass_constraints"] = [
            line_constraint(op="!=", value=10)
        ]
        not_equal_candidate["violation_constraints"] = None
        not_equal_result = solve_plan(not_equal, "half-nm-not-equal", config)
        not_equal_cases = not_equal_result["candidates"][0]["polarities"]["pass"][
            "boundary_cases"
        ]
        self.assertEqual(
            [case["driver"]["target_dbu"] for case in not_equal_cases], [19, 21]
        )
        self.assertEqual(
            [
                case["variants"]["compact"]["measurements_dbu"][0]["value_dbu"]
                for case in not_equal_cases
            ],
            [19, 21],
        )

    def test_half_nm_area_threshold_uses_four_times_dbu_squared(self) -> None:
        plan = simple_plan()
        candidate = plan["candidates"][0]
        candidate["topology"]["layers"]["AA"]["components"][0]["rects"][0][
            "rc"
        ] = [0, 2, 0, 3]
        candidate["pass_constraints"] = [
            {
                "id": "area",
                "kind": "orthogonal_region_area",
                "outer": [[0, 0], [0, 3], [2, 3], [2, 0]],
                "holes": [],
                "op_literal": "==",
                "threshold_literal": {"value": 6, "units": "nm^2"},
            }
        ]
        candidate["violation_constraints"] = None
        result = solve_plan(
            plan, "half-nm-area", fast_config(target_dbu_nm="0.5")
        )
        case = first_boundary_case(result)
        compact = case["variants"]["compact"]
        self.assertTrue(compact["stage5_eligible"])
        self.assertEqual(
            case["targets"][0]["threshold_grid"],
            {"numerator": 24, "denominator": 1},
        )
        self.assertEqual(compact["measurements_dbu"][0]["value_dbu"], 24)
        self.assertEqual(
            compact["measurements_dbu"][0]["value_physical_exact"],
            {"numerator": 6, "denominator": 1},
        )

    def test_half_nm_large_length_scales_horizon_without_exhaustion(self) -> None:
        plan = simple_plan()
        candidate = plan["candidates"][0]
        candidate["pass_constraints"] = [line_constraint(op=">=", value=1000)]
        candidate["violation_constraints"] = None
        config = fast_config(
            target_dbu_nm="0.5",
            horizon_multipliers=(1, 2),
            max_horizon_dbu=4096,
        )
        result = solve_plan(plan, "half-nm-large-length", config)
        case = first_boundary_case(result)
        feasibility = case["feasibility"]
        compact = case["variants"]["compact"]
        self.assertIn(feasibility["status"], {"SOLVED_FEASIBLE", "SOLVED_OPTIMAL"})
        self.assertNotIn(
            feasibility["status"], {"SEARCH_TIMEOUT", "SEARCH_BOUND_EXHAUSTED"}
        )
        self.assertEqual(feasibility["attempts"][0]["horizon_dbu"], 2004)
        self.assertTrue(compact["stage5_eligible"])
        self.assertEqual(compact["measurements_dbu"][0]["value_dbu"], 2000)

    def test_all_variants_and_polarities_are_independent(self) -> None:
        result = solve_plan(simple_plan(), "rule", fast_config())
        self.assertEqual(result["processing_status"], "COMPLETE")
        self.assertEqual(result["summary"]["eligible_solution_count"], 5)
        polarities = result["candidates"][0]["polarities"]
        signatures: set[str] = set()
        for polarity in ("pass", "violation"):
            self.assertEqual(polarities[polarity]["obligation"], "PRESENT")
            variants = polarities[polarity]["boundary_cases"][0]["variants"]
            self.assertEqual(set(variants), {"compact", "wide", "tall"})
            eligible = [item for item in variants.values() if item["stage5_eligible"]]
            polarity_signatures = {item["geometry_signature"] for item in eligible}
            self.assertEqual(len(polarity_signatures), len(eligible))
            signatures.update(polarity_signatures)
            self.assertTrue(variants["compact"]["stage5_eligible"])
        schema_validate(result, SOLVE_RESULT_SCHEMA_PATH, label="unit solve result")

    def test_violation_literal_is_not_inverted(self) -> None:
        plan = simple_plan()
        literal = line_constraint(op="==", value=4)
        candidate = plan["candidates"][0]
        candidate["pass_constraints"] = [copy.deepcopy(literal)]
        candidate["violation_constraints"] = [copy.deepcopy(literal)]
        result = solve_plan(plan, "rule", fast_config())
        for polarity in ("pass", "violation"):
            compact = first_boundary_case(result, polarity)["variants"]["compact"]
            self.assertEqual(compact["measurements_dbu"][0]["value_dbu"], 4)

    def test_null_side_is_recorded_once_and_empty_side_solves(self) -> None:
        plan = simple_plan()
        candidate = plan["candidates"][0]
        candidate["pass_constraints"] = []
        candidate["violation_constraints"] = None
        result = solve_plan(plan, "rule", fast_config())
        polarities = result["candidates"][0]["polarities"]
        self.assertEqual(polarities["violation"]["obligation"], "NULL")
        self.assertNotIn("variants", polarities["violation"])
        self.assertEqual(len(polarities["pass"]["boundary_cases"][0]["variants"]), 3)

    def test_off_grid_equality_suppresses_variants_honestly(self) -> None:
        plan = simple_plan()
        plan["candidates"][0]["pass_constraints"] = [
            line_constraint(op="==", value="0.5")
        ]
        result = solve_plan(plan, "rule", fast_config())
        obligation = result["candidates"][0]["polarities"]["pass"]
        case = obligation["boundary_cases"][0]
        self.assertEqual(case["feasibility"]["status"], "DBU_UNREPRESENTABLE")
        self.assertEqual(case["variants"], {})

    def test_bounded_infeasibility_is_not_global(self) -> None:
        plan = simple_plan()
        plan["candidates"][0]["pass_constraints"] = [
            line_constraint(op=">=", value=1000)
        ]
        config = fast_config(
            min_horizon_dbu=8,
            horizon_multipliers=(1,),
            max_horizon_dbu=8,
        )
        result = solve_plan(plan, "rule", config)
        obligation = result["candidates"][0]["polarities"]["pass"]
        feasibility = obligation["boundary_cases"][0]["feasibility"]
        self.assertEqual(feasibility["status"], "SEARCH_BOUND_EXHAUSTED")
        self.assertNotEqual(feasibility["status"], "PROVEN_INFEASIBLE")

    def test_exact_evaluator_checks_authored_operator(self) -> None:
        candidate = simple_plan()["candidates"][0]
        coordinates = {"x": {10: 0, 20: 2}, "y": {5: 0, 25: 1}}
        evaluated = evaluate_solution(
            candidate, "pass", coordinates, fast_config(), variant="compact"
        )
        self.assertFalse(evaluated["valid"])
        self.assertFalse(
            constraint_satisfied_exact(candidate["pass_constraints"][0], 2, Fraction(1))
        )

    def test_int64_domain_guard(self) -> None:
        with self.assertRaises(InternalSolverError):
            build_cp_sat_model(
                simple_plan()["candidates"][0],
                "pass",
                horizon_dbu=INT_TOO_LARGE,
                variant="compact",
                config=fast_config(max_horizon_dbu=INT_TOO_LARGE),
            )


def _polarity(result: dict, name: str = "pass") -> dict:
    return result["candidates"][0]["polarities"][name]


def _case(result: dict, name: str = "pass", index: int = 0) -> dict:
    return _polarity(result, name)["boundary_cases"][index]


def _compact_measurement(case: dict, index: int = 0) -> int:
    return case["variants"]["compact"]["boundary_evidence"]["constraints"][index][
        "measured_dbu"
    ]


class DiscreteBoundaryCompilerTests(unittest.TestCase):
    def test_every_operator_uses_exact_grid_semantics(self) -> None:
        q = Fraction(7, 2)
        expected = {
            "<": (("upper",), (3,), False),
            "<=": (("upper",), (3,), False),
            ">": (("lower",), (4,), False),
            ">=": (("lower",), (4,), False),
            "==": ((), (), True),
            "!=": (("lower", "upper"), (3, 4), False),
        }
        for operator, value in expected.items():
            compiled = compile_discrete_boundary(operator, q)
            self.assertEqual((compiled.sides, compiled.targets, compiled.impossible), value)

        exact = compile_discrete_boundary("==", Fraction(10))
        self.assertEqual(exact.targets, (10,))
        neq = compile_discrete_boundary("!=", Fraction(10))
        self.assertEqual(neq.targets, (9, 11))


class BoundaryCasePlanningTests(unittest.TestCase):
    def test_empty_single_null_and_multiple_not_equal(self) -> None:
        candidate = simple_plan()["candidates"][0]
        candidate["pass_constraints"] = []
        self.assertEqual(
            [case["case_id"] for case in plan_boundary_cases(candidate, "pass", "1")],
            ["single"],
        )

        candidate["pass_constraints"] = [
            line_constraint(identifier="first", op="!=", value=3),
            line_constraint(identifier="second", op="!=", value=5),
        ]
        cases = plan_boundary_cases(candidate, "pass", "1")
        self.assertEqual(
            [case["case_id"] for case in cases],
            [
                "neq-000-lower",
                "neq-000-upper",
                "neq-001-lower",
                "neq-001-upper",
            ],
        )
        self.assertEqual(len(cases), 4)

        plan = simple_plan()
        plan["candidates"][0]["violation_constraints"] = None
        result = solve_plan(plan, "null", fast_config())
        self.assertEqual(_polarity(result, "violation")["obligation"], "NULL")
        self.assertNotIn("boundary_cases", _polarity(result, "violation"))

    def test_not_equal_zero_retains_impossible_lower_and_solves_upper(self) -> None:
        plan = simple_plan()
        candidate = plan["candidates"][0]
        candidate["pass_constraints"] = [
            line_constraint(identifier="zero", op="!=", value=0)
        ]
        candidate["violation_constraints"] = None
        result = solve_plan(plan, "neq-zero", fast_config())
        lower, upper = _polarity(result)["boundary_cases"]
        self.assertEqual(lower["case_status"], "IMPOSSIBLE")
        self.assertEqual(lower["driver"]["target_dbu"], -1)
        self.assertEqual(lower["variants"], {})
        self.assertEqual(upper["driver"]["target_dbu"], 1)
        self.assertEqual(_compact_measurement(upper), 1)


class BoundarySolveTests(unittest.TestCase):
    def test_solver_hits_each_single_boundary_operator(self) -> None:
        for operator, expected in {
            "<": 9,
            "<=": 10,
            ">": 11,
            ">=": 10,
            "==": 10,
        }.items():
            plan = simple_plan()
            candidate = plan["candidates"][0]
            candidate["pass_constraints"] = [
                line_constraint(identifier=operator, op=operator, value=10)
            ]
            candidate["violation_constraints"] = None
            result = solve_plan(plan, f"operator-{operator}", fast_config())
            self.assertEqual(_compact_measurement(_case(result)), expected)

    def test_equality_pass_and_not_equal_violation_generate_10_9_11(self) -> None:
        plan = simple_plan()
        candidate = plan["candidates"][0]
        candidate["pass_constraints"] = [line_constraint(op="==", value=10)]
        candidate["violation_constraints"] = [line_constraint(op="!=", value=10)]
        result = solve_plan(plan, "eq-neq", fast_config())
        self.assertEqual(_compact_measurement(_case(result, "pass")), 10)
        violation_cases = _polarity(result, "violation")["boundary_cases"]
        self.assertEqual(
            [_compact_measurement(case) for case in violation_cases], [9, 11]
        )
        for case in violation_cases:
            self.assertEqual(set(case["variants"]), {"compact", "wide", "tall"})

    def test_support_is_hard_but_excluded_from_boundary_slack(self) -> None:
        plan = simple_plan()
        candidate = plan["candidates"][0]
        candidate["support_constraints"] = [
            line_constraint(identifier="support-min", op=">=", value=10)
        ]
        candidate["pass_constraints"] = [
            line_constraint(identifier="pass-min", op=">=", value=3)
        ]
        candidate["violation_constraints"] = None
        result = solve_plan(plan, "support-scope", fast_config())
        case = _case(result)
        self.assertEqual(case["boundary_quality"]["max_slack"], 7)
        self.assertEqual(case["boundary_quality"]["total_slack"], 7)
        evidence = case["variants"]["compact"]["boundary_evidence"]
        self.assertEqual([item["constraint_id"] for item in evidence["constraints"]], ["pass-min"])
        self.assertTrue(case["variants"]["compact"]["stage5_eligible"])

    def test_off_grid_not_equal_and_constraint_order_have_linear_coverage(self) -> None:
        plan = simple_plan()
        candidate = plan["candidates"][0]
        candidate["pass_constraints"] = [
            line_constraint(identifier="a", op="!=", value="3.5"),
            line_constraint(identifier="b", op="!=", value=7),
        ]
        candidate["violation_constraints"] = None
        result = solve_plan(plan, "multi", fast_config())
        cases = _polarity(result)["boundary_cases"]
        self.assertEqual(len(cases), 4)
        self.assertEqual(
            [case["driver"]["target_dbu"] for case in cases], [3, 4, 6, 8]
        )

        reordered = copy.deepcopy(plan)
        reordered["candidates"][0]["pass_constraints"].reverse()
        reordered_result = solve_plan(reordered, "multi-reordered", fast_config())
        reordered_cases = _polarity(reordered_result)["boundary_cases"]
        by_driver = {
            (case["driver"]["constraint_id"], case["driver"]["side"]):
            case["driver"]["target_dbu"]
            for case in reordered_cases
        }
        self.assertEqual(
            by_driver,
            {("a", "lower"): 3, ("a", "upper"): 4, ("b", "lower"): 6, ("b", "upper"): 8},
        )

    def test_area_boundary_can_be_proven_closest_with_nonzero_slack(self) -> None:
        plan = simple_plan()
        candidate = plan["candidates"][0]
        candidate["topology"]["layers"]["AA"]["components"][0]["rects"][0]["rc"] = [
            0, 1, 0, 1
        ]
        candidate["support_constraints"] = [
            {
                **line_constraint(identifier="min-w", op=">=", value=2, left=0, right=1),
                "axis": "H",
            },
            {
                **line_constraint(identifier="min-h", op=">=", value=2, left=0, right=1),
                "axis": "V",
                "coord_a": {"axis": "y", "pos": 0},
                "coord_b": {"axis": "y", "pos": 1},
            },
        ]
        candidate["pass_constraints"] = [
            {
                "id": "area",
                "kind": "orthogonal_region_area",
                "outer": [[0, 0], [0, 1], [1, 1], [1, 0]],
                "holes": [],
                "op_literal": ">=",
                "threshold_literal": {"value": 5, "units": "nm^2"},
            }
        ]
        candidate["violation_constraints"] = None
        result = solve_plan(plan, "area-slack", fast_config())
        case = _case(result)
        self.assertEqual(case["boundary_quality"]["quality"], "BOUNDARY_OPTIMAL")
        self.assertEqual(case["boundary_quality"]["max_slack"], 1)
        compact = case["variants"]["compact"]
        self.assertTrue(compact["stage5_eligible"])
        self.assertEqual(compact["boundary_evidence"]["constraints"][0]["units_dbu"], "DBU^2")
        self.assertEqual(compact["boundary_evidence"]["constraints"][0]["slack_dbu"], 1)

    def test_boundary_timeout_with_feasible_seed_remains_best_effort_eligible(self) -> None:
        original = solver_module._solve_phase

        def selective_timeout(*args, **kwargs):
            if kwargs.get("phase") == "boundary_max":
                return {
                    "status": "SEARCH_TIMEOUT",
                    "failure_reason": "injected boundary-only timeout",
                    "attempts": [],
                }
            return original(*args, **kwargs)

        with patch.object(solver_module, "_solve_phase", side_effect=selective_timeout):
            result = solve_plan(simple_plan(), "boundary-timeout", fast_config())
        case = _case(result)
        self.assertEqual(
            case["boundary_quality"]["quality"], "BOUNDARY_FEASIBLE_NOT_PROVEN"
        )
        self.assertTrue(case["variants"]["compact"]["stage5_eligible"])


def point(op=">=", value=5, units="nm", a=None, b=None):
    return {"id": "corner", "kind": "point_distance", "point_a": a or [5, 10],
            "point_b": b or [25, 20], "op_literal": op,
            "threshold_literal": {"value": value, "units": units}}


def point_plan(op=">=", value=5):
    plan = simple_plan()
    plan["candidates"][0]["pass_constraints"] = [point(op, value)]
    plan["candidates"][0]["violation_constraints"] = [point("<", value)]
    return plan


class PointDistanceTests(unittest.TestCase):
    def test_point_distance_geometry_contract(self):
        plan = point_plan()
        raw = {key: plan[key] for key in ("status", "unsupported", "candidates")}
        self.assertFalse(validate_ssp_geometry(raw).errors)
        for b in ([5, 20], [25, 10], [5, 10], [129, 20], [True, 20]):
            changed = copy.deepcopy(raw)
            changed["candidates"][0]["pass_constraints"][0]["point_b"] = b
            self.assertTrue(validate_ssp_geometry(changed).errors, b)
        for value, units in ((-1, "nm"), (5, "nm^2")):
            changed = copy.deepcopy(raw)
            changed["candidates"][0]["pass_constraints"][0] = point(value=value, units=units)
            self.assertTrue(validate_ssp_geometry(changed).errors, (value, units))

    def test_exact_units_and_original_length(self):
        self.assertEqual(threshold_to_grid_fraction(point(value=23), "0.5"), 2116)
        self.assertEqual(threshold_to_grid_fraction(point(value="0.023", units="um"), "0.5"), 2116)
        self.assertEqual(threshold_to_grid_fraction(point(value="1.25"), "0.5"), Fraction(25, 4))
        with self.assertRaises(DbuUnrepresentable):
            compile_constraint_comparison(point("==", "1.25"), "0.5")
        with self.assertRaises(ValueError):
            threshold_to_grid_fraction(point(value=-1), "0.5")

    def test_exhaustive_small_grid_oracle_all_operators(self):
        ops = {"<": operator.lt, "<=": operator.le, ">": operator.gt,
               ">=": operator.ge, "==": operator.eq, "!=": operator.ne}
        for op, predicate in ops.items():
            for threshold in (0, 1, 5, "4.5"):
                c = point(op, threshold)
                comparison = compile_constraint_comparison(c, "1") if not (op == "==" and threshold == "4.5") else None
                for dx, dy in itertools.product(range(1, 7), repeat=2):
                    coords = {"x": {10: 0, 20: dx}, "y": {5: 0, 25: dy}}
                    expected = predicate(Fraction(dx*dx+dy*dy), Fraction(threshold)**2)
                    measured = measure_constraint_dbu(c, coords)
                    self.assertEqual(constraint_satisfied_exact(c, measured, Fraction(1)), expected)
                    if comparison is not None:
                        actual = comparison.tautology or ops[comparison.operator](measured, comparison.bound)
                        self.assertEqual(actual, expected)

    def test_compiler_all_quadrants_and_exact_products(self):
        for a, b in (([5,10],[25,20]), ([25,20],[5,10]), ([5,20],[25,10]), ([25,10],[5,20])):
            candidate = point_plan("==")["candidates"][0]
            candidate["pass_constraints"] = [point("==", a=a, b=b)]
            bundle = build_cp_sat_model(candidate, "pass", horizon_dbu=10, variant="feasibility", config=fast_config())
            bundle.model.add(bundle.x_vars[10] == 1)
            bundle.model.add(bundle.y_vars[5] == 1)
            bundle.model.add(bundle.x_vars[20] == 4)
            bundle.model.add(bundle.y_vars[25] == 5)
            solver = cp_model.CpSolver()
            self.assertEqual(solver.solve(bundle.model), cp_model.OPTIMAL)
            bundle.model.add(bundle.x_vars[20] == 5)
            self.assertEqual(solver.solve(bundle.model), cp_model.INFEASIBLE)

    def test_active_points_polarity_isolation_and_tamper(self):
        candidate = point_plan()["candidates"][0]
        candidate["violation_constraints"][0]["point_b"] = [100, 101]
        self.assertNotIn(101, active_coordinate_indices(candidate, "pass")["x"])
        coords = {"x": {0: 0, 10: 1, 20: 4, 128: 1024}, "y": {0: 0, 5: 1, 25: 5, 128: 1024}}
        result = evaluate_solution(candidate, "pass", coords, fast_config(), variant="compact")
        self.assertTrue(result["valid"])
        m = result["measurements_dbu"][0]
        self.assertEqual((m["dx_dbu"], m["dy_dbu"], m["value_dbu"]), (3, 4, 25))
        self.assertEqual(m["measurement_space"], "squared_distance")
        coords["y"][25] = 3
        self.assertFalse(evaluate_solution(candidate, "pass", coords, fast_config(), variant="compact")["valid"])

    def test_unattainable_boundary_and_equality(self):
        # Positive integer legs cannot attain radius 3 exactly. Closest >=3 is sqrt(10).
        result = solve_plan(point_plan(value=3), "point", config=fast_config(max_horizon_dbu=64))
        case = result["candidates"][0]["polarities"]["pass"]["boundary_cases"][0]
        compact = case["variants"]["compact"]
        self.assertEqual(compact["measurements_dbu"][0]["value_dbu"], 10)
        self.assertEqual(compact["boundary_evidence"]["max_slack"], 1)
        self.assertTrue(compact["stage5_eligible"])
        candidate = point_plan("==", 3)["candidates"][0]
        bundle = build_cp_sat_model(candidate, "pass", horizon_dbu=8, variant="feasibility", config=fast_config())
        self.assertEqual(cp_model.CpSolver().solve(bundle.model), cp_model.INFEASIBLE)

    def test_not_equal_sides_and_overflow(self):
        candidate = point_plan("!=")["candidates"][0]
        cases = plan_boundary_cases(candidate, "pass", "1")
        self.assertEqual([case["driver"]["target_dbu"] for case in cases], [24, 26])
        for case in cases:
            bundle = build_cp_sat_model(candidate, "pass", horizon_dbu=12, variant="boundary_max", config=fast_config(), boundary_case=case)
            solver = cp_model.CpSolver()
            self.assertEqual(solver.solve(bundle.model), cp_model.OPTIMAL)
            coords = {"x": {i: solver.value(v) for i,v in bundle.x_vars.items()},
                      "y": {i: solver.value(v) for i,v in bundle.y_vars.items()}}
            self.assertTrue(evaluate_solution(candidate,"pass",coords,fast_config(),variant="boundary_max",boundary_case=case)["valid"])
        with self.assertRaises(InternalSolverError):
            build_cp_sat_model(candidate,"pass",horizon_dbu=2**63,variant="feasibility",config=fast_config(),boundary_case=cases[0])


class RandomTargetTests(unittest.TestCase):
    def test_default_contract_and_invalid_counts(self):
        profile = SolveConfig().to_profile()
        self.assertEqual(profile["variants"], ["compact", "wide", "tall"])
        self.assertNotIn("random_target_sampling", profile)
        self.assertNotIn("random_target", profile["phase_time_limits_s"])
        for count in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                SolveConfig(random_target_count=count)

    def test_targets_use_physical_gaps_and_direct_bounds(self):
        candidate = simple_plan()["candidates"][0]
        seed = sampling_seed(candidate, random_seed=1, candidate_id="c", polarity="pass",
                             case_id="single", ordinal=0, footprint_factor="1.5")
        kwargs = dict(target_dbu_nm="1", max_gap_dbu=30, seed=seed)
        targets = sample_gap_targets(candidate, "pass", **kwargs)
        self.assertEqual(targets, sample_gap_targets(candidate, "pass", **kwargs))
        self.assertEqual([(g["axis"], g["left"], g["right"]) for g in targets["gaps"]],
                         [("x", 10, 20), ("y", 5, 25)])
        self.assertEqual(targets["gaps"][0]["lower_dbu"], 3)
        self.assertTrue(all(g["lower_dbu"] <= g["target_dbu"] <= g["upper_dbu"] for g in targets["gaps"]))
        self.assertNotEqual(seed, sampling_seed(candidate, random_seed=2, candidate_id="c", polarity="pass",
                                              case_id="single", ordinal=0, footprint_factor="1.5"))

    def test_budgeted_targets_keep_fixed_boundary_and_total_budget(self):
        candidate = simple_plan()["candidates"][0]
        totals = set()
        for seed in range(32):
            targets = sample_gap_targets(candidate, "pass", target_dbu_nm="1", max_gap_dbu=40,
                                         seed=seed, footprint_limit_dbu=40, reference_footprint_dbu=4,
                                         boundary_evidence={"max_slack": 0, "constraints": [
                                             {"constraint_id": "width", "target_dbu": 3}]})
            self.assertEqual(targets["gaps"][0]["target_dbu"], 3)
            total = sum(g["target_dbu"] for g in targets["gaps"])
            self.assertEqual(total, targets["target_footprint_dbu"])
            self.assertTrue(4 <= total <= 40)
            totals.add(total)
        self.assertGreater(len(totals), 16)

    def test_samples_keep_boundary_and_deduplicate_reproducibly(self):
        config = fast_config(random_target_count=6, random_target_time_limit_s=2)
        result = solve_plan(simple_plan(), "sampling", config)
        schema_validate(result, SOLVE_RESULT_SCHEMA_PATH, label="sampled result")
        repeat = solve_plan(simple_plan(), "sampling", config)
        for polarity in ("pass", "violation"):
            case = first_boundary_case(result, polarity)
            variants = case["variants"]
            self.assertEqual(list(variants), list(config.variant_names))
            accepted = [v for v in variants.values() if v["stage5_eligible"]]
            self.assertEqual(len(accepted), 7)
            self.assertEqual(len({v["geometry_signature"] for v in accepted}), 7)
            for value in accepted:
                self.assertTrue(value["boundary_evidence"]["max_slack"] == 0)
                self.assertTrue(value["boundary_evidence"]["total_slack"] == 0)
                self.assertEqual(value["coordinates_dbu"]["x"]["0"], 0)
                self.assertEqual(value["coordinates_dbu"]["x"]["128"], 1024)
                repeated = first_boundary_case(repeat, polarity)["variants"][value["variant"]]
                self.assertEqual(value["geometry_signature"], repeated["geometry_signature"])
                if "sampling" in value:
                    self.assertEqual(value["sampling"], repeated["sampling"])

    def test_rigid_pattern_does_not_manufacture_diversity_by_translation(self):
        plan = simple_plan()
        height = line_constraint(identifier="height", op="==", value=4, left=5, right=25)
        height["axis"] = "V"
        height["coord_a"]["axis"] = height["coord_b"]["axis"] = "y"
        plan["candidates"][0]["support_constraints"] = [height]
        plan["candidates"][0]["violation_constraints"] = None
        result = solve_plan(plan, "rigid", fast_config(random_target_count=4, random_target_time_limit_s=2))
        variants = first_boundary_case(result)["variants"]
        self.assertEqual(sum(v["stage5_eligible"] for v in variants.values()), 1)
        self.assertTrue(variants["compact"]["stage5_eligible"])
        self.assertEqual(result["candidates"][0]["polarities"]["violation"]["obligation"], "NULL")

    def test_not_equal_cases_keep_both_sides(self):
        plan = simple_plan()
        plan["candidates"][0]["pass_constraints"] = [line_constraint(op="!=", value=10)]
        plan["candidates"][0]["violation_constraints"] = None
        result = solve_plan(plan, "neq", fast_config(random_target_count=2, random_target_time_limit_s=2))
        cases = result["candidates"][0]["polarities"]["pass"]["boundary_cases"]
        self.assertEqual([c["driver"]["target_dbu"] for c in cases], [9, 11])
        for case, width in zip(cases, (9, 11)):
            for value in case["variants"].values():
                if value["stage5_eligible"]:
                    coords = value["coordinates_dbu"]["x"]
                    self.assertEqual(coords["20"] - coords["10"], width)

    def test_named_run_exports_samples_and_calibre_inventory(self):
        from scalepattern.artifact_io import read_json
        from scalepattern.config.registry import ASAP7_DATA
        from scalepattern.gds.export_gds import export_run, read_export
        from scalepattern.solver.run_lifecycle import init_run_from_ssp, solve

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            frozen = read_json(ASAP7_DATA / "ssps/gpt61_terra/1_WELL.W.1.json")
            run = init_run_from_ssp(root / "sample-run", frozen, k=3)
            solve(run)
            export_run(run)
            entries = read_export(run)["entries"]
            variants = {r["variant"] for r in entries if r["status"] == "EXPORTED"}
            self.assertEqual(variants, {"compact", "sample_000", "sample_001", "sample_002"})
