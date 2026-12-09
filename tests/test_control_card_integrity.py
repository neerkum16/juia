"""Regression tests for control-card completeness and JOB condition guards."""

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent.main import run_job
from agent.output.diagram_generator import extract_files_from_dd
from agent.parser.control_cards import format_auxiliary_control_cards
from agent.parser.jcl_splitter import (
    detect_unsupported_jcl_constructs, split_jcl_into_steps,
)
from agent.parser.utility_classifier import classify_steps
from agent.validator import code_validator, self_correction_loop
from tests.test_ai_response_contracts import (
    fake_client, load_ai_module, valid_decoding,
)


FILTER = " INCLUDE COND=(1,1,CH,EQ,C'Z')"
COPY = " COPY FROM(IN) TO(OUT) USING(CTL1)"


def tool_job(auxiliary="", operators=COPY):
    return (
        "//BATCH JOB CLASS=A\n"
        "//S1 EXEC PGM=ICETOOL\n"
        "//IN DD DSN=PROD.INPUT,DISP=SHR\n"
        "//OUT DD DSN=PROD.OUTPUT,DISP=(NEW,CATLG,DELETE)\n"
        "//TOOLIN DD *\n" + operators + "\n/*\n" + auxiliary
    )


def parsed_step(jcl, cntl_folder=None):
    return classify_steps(split_jcl_into_steps(jcl, cntl_folder))[0]


class ControlCardIntegrityTests(unittest.TestCase):
    def assert_preflight_incomplete(self, jcl, cntl_folder=None, expected=""):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "input.jcl"
            source.write_text(jcl, encoding="utf-8")
            decoder = Mock(side_effect=AssertionError("Model resources must not load"))
            result = run_job(
                source, cntl_folder=cntl_folder or temp,
                output_folder=Path(temp) / "outputs", decoder_factory=decoder,
            )
            self.assertEqual(result["status"], "incomplete", result["errors"])
            self.assertTrue(any(expected in item for item in result["warnings"]),
                            result["warnings"])
            self.assertEqual(result["code_paths"], {})
            self.assertTrue(Path(result["artifacts"]["result"]).is_file())
            decoder.assert_not_called()

    def test_external_sysin_concatenation_keeps_members_and_continuations(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "FIRST.cntl").write_text(" SORT FIELDS=COPY\n", encoding="utf-8")
            (Path(temp) / "SECOND.cntl").write_text(" OUTREC BUILD=(1,10)\n", encoding="utf-8")
            jcl = (
                "//BATCH JOB CLASS=A\n//S1 EXEC PGM=SORT\n"
                "//SYSIN DD DSN=LIB(FIRST),DISP=SHR\n"
                "// DD DISP=SHR,\n//  DSN=LIB(SECOND)\n"
            )
            step = parsed_step(jcl, temp)
            self.assertEqual(step["sysin_source"], "external_resolved")
            self.assertEqual(step["sysin_content"],
                             " SORT FIELDS=COPY\n OUTREC BUILD=(1,10)\n")
            self.assertEqual([dd["ddname"] for dd in step["dd_statements"]],
                             ["SYSIN", "SYSIN"])
            self.assertTrue(step["dd_statements"][1]["is_concatenation"])
            self.assertEqual(step["control_cards"][0]["datasets"],
                             ["LIB(FIRST)", "LIB(SECOND)"])
            self.assertEqual(step["unsupported_constructs"], [])
            self.assertEqual(detect_unsupported_jcl_constructs(jcl), [])

    def test_mixed_inline_external_concatenation_preserves_record_boundaries(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "MIDDLE.cntl").write_text(
                " OUTREC BUILD=(1,10)  ", encoding="utf-8",
            )
            step = parsed_step(
                "//S1 EXEC PGM=SORT\n"
                "//SYSIN DD *\n SORT FIELDS=COPY  \n/*\n"
                "// DD DSN=LIB(MIDDLE),DISP=SHR\n"
                "// DD *\n OPTION EQUALS\n/*\n", temp,
            )
            self.assertEqual(step["sysin_content"],
                             " SORT FIELDS=COPY  \n"
                             " OUTREC BUILD=(1,10)  \n OPTION EQUALS")
            self.assertEqual(step["sysin_source"], "inline")
            self.assertEqual(len(step["dd_statements"]), 3)

    def test_missing_later_sysin_member_cannot_be_reported_resolved_or_generated(self):
        class Session:
            api_client = object()

            def is_ready(self):
                return True

            def decode_step(self, original):
                return {
                    "step_name": original["step_name"], "utility_type": "DFSORT",
                    "decode_status": "success", "input_files": [], "output_files": [],
                }

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "FIRST.cntl").write_text(" SORT FIELDS=COPY\n", encoding="utf-8")
            jcl = (
                "//BATCH JOB CLASS=A\n//S1 EXEC PGM=SORT\n"
                "//SYSIN DD DSN=LIB(FIRST),DISP=SHR\n"
                "// DD DSN=LIB(MISSING),DISP=SHR\n"
            )
            step = parsed_step(jcl, temp)
            self.assertEqual(step["sysin_source"], "external_unresolved")
            self.assertIn("MISSING", step["sysin_warning"])
            source = Path(temp) / "input.jcl"
            source.write_text(jcl, encoding="utf-8")
            generate, validate = Mock(), Mock()
            result = run_job(
                source, temp, Path(temp) / "outputs", decoder_factory=Session,
                generator=generate, validator=validate,
            )
            self.assertEqual(result["status"], "incomplete", result["errors"])
            generate.assert_not_called()
            validate.assert_not_called()

    def test_data_dd_concatenation_retains_both_lineage_inputs(self):
        step = parsed_step(
            "//S1 EXEC PGM=SORT\n"
            "//SORTIN DD DSN=PROD.FIRST,DISP=SHR\n"
            "// DD DSN=PROD.SECOND,DISP=SHR\n"
            "//SYSIN DD *\n SORT FIELDS=COPY\n/*\n"
        )
        self.assertEqual(extract_files_from_dd(step),
                         (["PROD.FIRST", "PROD.SECOND"], []))

    def test_concatenation_keeps_library_identity_for_duplicate_member_names(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "ONE.cntl").write_text("WRONG", encoding="utf-8")
            jcl = (
                "//S1 EXEC PGM=SORT\n"
                "//SYSIN DD DSN=LIBA(ONE),DISP=SHR\n"
                "// DD DSN=LIBB(ONE),DISP=SHR\n"
            )
            self.assertEqual(parsed_step(jcl, temp)["sysin_source"], "external_unresolved")
            (Path(temp) / "LIBA(ONE).cntl").write_text(" SORT FIELDS=COPY", encoding="utf-8")
            (Path(temp) / "LIBB(ONE).cntl").write_text(" OUTREC BUILD=(1,10)", encoding="utf-8")
            step = parsed_step(jcl, temp)
            self.assertEqual(step["sysin_content"],
                             " SORT FIELDS=COPY\n OUTREC BUILD=(1,10)")

    def test_concatenated_toolin_discovers_controls_in_later_member(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "OPS.cntl").write_text(
                " COPY FROM(IN) TO(OUT) USING(CTL2)", encoding="utf-8",
            )
            jcl = tool_job(
                "// DD DSN=LIB(OPS),DISP=SHR\n"
                "//CTL1CNTL DD *\n" + FILTER + "\n/*\n"
                "//CTL2CNTL DD *\n OUTREC BUILD=(1,10)\n/*\n"
            )
            step = parsed_step(jcl, temp)
            self.assertEqual([group["ddname"] for group in step["control_cards"]],
                             ["TOOLIN", "CTL1CNTL", "CTL2CNTL"])
            self.assertIn("USING(CTL2)", step["sysin_content"])
            self.assertEqual(step["unsupported_constructs"], [])

    def test_inline_auxiliary_cards_reach_all_four_prompts(self):
        step = parsed_step(tool_job("//CTL1CNTL DD *\n" + FILTER + "\n/*\n"))
        decoder = load_ai_module("agent.decoder.claude_decoder")
        generator = load_ai_module("agent.generator.pyspark_generator")
        decoded = dict(valid_decoding(), step_name="S1", utility_type="ICETOOL",
                       pgm="ICETOOL")
        prompts = {
            "decode": decoder.build_decode_prompt(step, ""),
            "generate": generator.build_generation_prompt(decoded, step),
            "validate": code_validator.build_validation_prompt(decoded, step, "pass\n"),
            "correct": self_correction_loop.build_correction_prompt(
                decoded, step, "pass\n", {"issues_found": ["Missing filter"]}, 1,
            ),
        }
        for phase, prompt in prompts.items():
            with self.subTest(phase=phase):
                self.assertIn(FILTER, prompt)
                self.assertIn("DD CTL1CNTL", prompt)
        # TOOLIN remains the operator stream; auxiliary DFSORT cards stay
        # separately identifiable instead of overwriting those operators.
        self.assertEqual(step["sysin_content"], COPY)

    def test_external_auxiliary_concatenation_resolves_in_order_and_is_not_data(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "FILTER.cntl").write_text(FILTER + "\n", encoding="utf-8")
            jcl = tool_job(
                "//CTL1CNTL DD DISP=SHR,\n//  DSN=LIB(FILTER)\n"
                "// DD *\n OUTREC BUILD=(1,10)\n/*\n"
            )
            step = parsed_step(jcl, temp)
            auxiliary = format_auxiliary_control_cards(step)
            self.assertIn(FILTER + "\n OUTREC BUILD=(1,10)", auxiliary)
            self.assertEqual(step["control_cards"][1]["datasets"], ["LIB(FILTER)"])
            self.assertEqual(extract_files_from_dd(step),
                             (["PROD.INPUT"], ["PROD.OUTPUT"]))

    def test_auxiliary_dd_can_precede_toolin_and_comments_do_not_require_dds(self):
        jcl = (
            "//S1 EXEC PGM=ICETOOL\n"
            "//CTL1CNTL DD *\n" + FILTER + "\n/*\n"
            "//TOOLIN DD *\n* COPY USING(NOPE)\n" + COPY + "\n/*\n"
        )
        step = parsed_step(jcl)
        self.assertEqual(step["unsupported_constructs"], [])
        self.assertIn(FILTER, format_auxiliary_control_cards(step))

    def test_missing_or_unresolved_auxiliary_controls_stop_before_models(self):
        for auxiliary in ("", "//CTL1CNTL DD DSN=LIB(MISSING),DISP=SHR\n"):
            with self.subTest(auxiliary=auxiliary):
                self.assert_preflight_incomplete(tool_job(auxiliary), expected="CTL1CNTL")

    def test_invalid_using_dependency_stops_before_models(self):
        for operand in ("(TOOLONG)", "(CTL1", "(&CTL)"):
            with self.subTest(operand=operand):
                self.assert_preflight_incomplete(
                    tool_job(operators=" COPY FROM(IN) TO(OUT) USING" + operand),
                    expected="USING",
                )

    def test_join_and_symbol_control_cards_are_available_to_model(self):
        step = parsed_step(
            "//S1 EXEC PGM=SORT\n//SYSIN DD *\n SORT FIELDS=COPY\n/*\n"
            "//JNF1CNTL DD *\n" + FILTER + "\n/*\n"
            "//SYMNAMES DD *\n ACCOUNT,1,10,CH\n/*\n"
        )
        auxiliary = format_auxiliary_control_cards(step)
        self.assertIn(FILTER, auxiliary)
        self.assertIn("ACCOUNT,1,10,CH", auxiliary)
        self.assertIn("DD SYMNAMES", auxiliary)

    def test_using_text_in_titles_does_not_create_control_dependencies(self):
        step = parsed_step(tool_job(
            operators=" DISPLAY FROM(IN) LIST(REPORT) TITLE('USING(NOPE)')",
        ))
        self.assertEqual(step["unsupported_constructs"], [])
        self.assertEqual(format_auxiliary_control_cards(step), "(none)")

    def test_application_dd_with_control_name_is_not_resolved_as_cards(self):
        step = parsed_step(
            "//S1 EXEC PGM=MYAPP\n"
            "//SYMNAMES DD DSN=PROD.APP.INPUT,DISP=SHR\n"
            "//SYSIN DD DUMMY\n"
        )
        self.assertEqual(step["utility_type"], "PROGRAM")
        self.assertEqual(step["unsupported_constructs"], [])
        self.assertFalse(step["dd_statements"][0].get("is_control", False))
        self.assertEqual(format_auxiliary_control_cards(step), "(none)")

    def test_decoded_artifact_retains_all_resolved_control_groups(self):
        step = parsed_step(tool_job("//CTL1CNTL DD *\n" + FILTER + "\n/*\n"))
        decoder = load_ai_module("agent.decoder.claude_decoder")
        result = decoder.decode_with_claude(
            step, "", fake_client(json.dumps(valid_decoding())),
        )
        self.assertEqual(result["decode_status"], "success")
        self.assertEqual(result["control_cards"], step["control_cards"])
        self.assertEqual(result["control_cards"][1]["content"], FILTER)

    def test_rag_retrieval_receives_auxiliary_control_logic(self):
        with patch.dict(sys.modules, {
            "chromadb": types.SimpleNamespace(),
            "sentence_transformers": types.SimpleNamespace(SentenceTransformer=object),
        }):
            module = load_ai_module("agent.decoder.step_decoder")
        session = module.DecoderSession.__new__(module.DecoderSession)
        session.api_client = object()
        session.embedding_model = object()
        session.chroma_collection = object()
        step = parsed_step(tool_job("//CTL1CNTL DD *\n" + FILTER + "\n/*\n"))
        with patch.object(module, "get_relevant_chunks", return_value="Reference") as retrieve, \
                patch.object(module, "decode_with_claude", return_value={}) as decode:
            session.decode_step(step)
        cards = retrieve.call_args.kwargs["sysin_content"]
        self.assertIn(COPY, cards)
        self.assertIn(FILTER, cards)
        self.assertEqual(decode.call_args.kwargs["step"]["sysin_content"], COPY)

    def test_job_condition_single_line_and_continuations_stop_before_models(self):
        for job in (
            "//BATCH JOB CLASS=A,COND=(4,LT)\n",
            "//BATCH JOB CLASS=A,\n//  COND=(4,LT)\n",
            "//BATCH JOB CLASS=A,\n//  MSGCLASS=X,\n//  COND=(4,\n//  LT)\n",
        ):
            with self.subTest(job=job):
                jcl = job + "//S1 EXEC PGM=SORT\n//SYSIN DD *\n SORT FIELDS=COPY\n/*\n"
                self.assert_preflight_incomplete(jcl, expected="conditional JOB")

    def test_cond_in_utility_control_cards_is_not_a_job_condition(self):
        jcl = (
            "//BATCH JOB CLASS=A\n//S1 EXEC PGM=SORT\n//SYSIN DD *\n"
            + FILTER + "\n SORT FIELDS=COPY\n/*\n"
        )
        self.assertEqual(detect_unsupported_jcl_constructs(jcl), [])


if __name__ == "__main__":
    unittest.main()
