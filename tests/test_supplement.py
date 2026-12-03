"""Tests for the 馆外补听席 (off-venue supplement listening desk).

Chosen flow: per-segment independent proofreading + source comparison; the desk
assembles only the currently evidenced + proofread + entitled versions.  These
tests encode the acceptance narrative from the task brief:

* normal session seats really display and sign receipts;
* the supplement window receives an openable guide file with segment/version ids;
* an old seat stuck on the previous version makes the new draft's source evidence
  insufficient; restoring the old seat fixes it;
* one two-segment reservation with a replacement and a single remaining segment
  proofreading slot lets the remote audience take the unchanged segment first,
  with a real shortfall notice, and the whole order is fulfilled later;
* revoking only one segment's entitlement keeps it out of the combined mail;
* old same-text proofs, old receipts and old assembly records stay verifiable.
"""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from subtitle_sim import engine, supplement as sup
from subtitle_sim.cli import main as sim_main
from subtitle_sim.common import Store, verify_doc
from subtitle_sim.supplement_cli import supplement_main
from subtitle_sim.viewer import Viewer

CONSENT_DIRECT = "trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"
CONSENT_RELAY = "trusted/consents/CONS-A-17-RELAY-OLD1.consent.json"
DATE = "2026-12-03"


class SupplementTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "scene"
        self.store = Store(self.root)
        self.sim_rc("init", "--force")
        self.sim_rc("login", "--seat", "new-1")
        self.sim_rc("login", "--seat", "old-1")
        self.sim_rc("negotiate", "--consent", str(self.root / CONSENT_DIRECT))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def sim_rc(self, *args: str) -> int:
        return sim_main([*args, "--root", str(self.root)])

    def desk_rc(self, *args: str) -> int:
        return supplement_main([*args, "--root", str(self.root)])

    def desk_json(self, *args: str) -> dict:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.desk_rc(*args, "--format", "json")
        self.assertEqual(0, code, out.getvalue())
        return json.loads(out.getvalue())

    def desk_fail(self, needle: str, *args: str) -> str:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = self.desk_rc(*args)
        self.assertEqual(2, code, f"expected rejection for {args}; stderr={err.getvalue()}")
        self.assertIn(needle, err.getvalue())
        return err.getvalue()

    def broadcast(self, sequence: str, version: int, text: str, note: str | None = None) -> dict:
        """Send + both seats really view + same-text confirmation."""
        meta = engine.send_message(
            self.store,
            sequence=sequence,
            version=version,
            body=text,
            note=note,
            kind="director-revision" if version > 1 else "ordinary-subtitle",
        )
        message_id = f"MSG-{sequence}-v{version}"
        Viewer(self.store, "new-1").view(message_id)
        Viewer(self.store, "old-1").view(message_id)
        engine.confirm_same_text(self.store, sequence, version)
        return meta

    def broadcast_new_seat_only(self, sequence: str, version: int, text: str) -> None:
        """A revised version that only the new seat has actually displayed."""
        engine.send_message(
            self.store,
            sequence=sequence,
            version=version,
            body=text,
            kind="director-revision",
        )
        Viewer(self.store, "new-1").view(f"MSG-{sequence}-v{version}")

    def ready_segment(self, sequence: str, version: int = 1) -> None:
        sup.source_check_segment(self.store, sequence, version, DATE)
        sup.proofread_segment(self.store, sequence, version)

    def guide_text(self, audience: str, assembly_id: str) -> str:
        return (self.root / f"supplement/outbox/{audience}/GUIDE-{assembly_id}.guide.txt").read_text(encoding="utf-8")


class SourceAndProofGateTest(SupplementTestBase):
    def test_source_check_only_accepts_verified_proof_and_never_uses_notes(self) -> None:
        secret_note = "备注密语-XYZ-绝不能出现在公开导览里"
        self.broadcast("SUB-201", 1, "公开正文第一句。", note=secret_note)
        sup.designate_segments(self.store, DATE, ["SUB-201"], "DESG-T1")
        sup.register_audience(self.store, "AUD-T1", "测试观众", DATE, ["SUB-201"], "RES-T1", "window")
        sup.set_slot_capacity(self.store, 1)

        src = sup.source_check_segment(self.store, "SUB-201", 1, DATE)
        self.assertEqual("broadcastable", src["verdict"])
        self.assertTrue(verify_doc(src, self.store.public_for("source")))
        self.assertIn("便签", "".join(src["excluded_sources"]))
        # Both real seat receipts are bound into the source check and still verify.
        self.assertEqual({"new-1", "old-1"}, set(src["receipts"]))
        for seat_id, ref in src["receipts"].items():
            receipt = self.store.read_json(self.root / ref["receipt_file"])
            self.assertTrue(verify_doc(receipt, self.store.public_for(seat_id)))
            self.assertEqual(ref["displayed_body_sha256"], src["body_sha256"])

        sup.proofread_segment(self.store, "SUB-201", 1)
        asm = sup.assemble_guide(self.store, "AUD-T1", DATE)
        dlv = sup.deliver_guide(self.store, asm["assembly_id"])
        sup.acknowledge_delivery(self.store, dlv["delivery_id"])

        guide = self.guide_text("AUD-T1", asm["assembly_id"])
        self.assertIn("场段编号: SUB-201", guide)
        self.assertIn("版次编号: v1", guide)
        self.assertIn("公开正文第一句。", guide)
        self.assertNotIn(secret_note, guide)
        self.assertNotIn("当班场记备注", guide)

        # A sticky note with different wording exists as a side artifact but is
        # never evidence: a not-broadcast v2 cannot get a source check.
        decoy = self.root / "decoy"
        decoy.mkdir(exist_ok=True)
        (decoy / "便签-SUB-201-v2.txt").write_text("便签里的假新词：完全不同的句子。", encoding="utf-8")
        self.broadcast_new_seat_only("SUB-201", 2, "正式新词 v2。")
        with self.assertRaises(sup.SimError) as ctx:
            sup.source_check_segment(self.store, "SUB-201", 2, DATE)
        self.assertIn("SOURCE_EVIDENCE_INSUFFICIENT", str(ctx.exception))
        self.assertFalse((self.root / "supplement/source/SRC-SUB-201-v2.source-check.json").exists())

        # Old seat catches up on the current version -> evidence becomes sufficient.
        Viewer(self.store, "old-1").view("MSG-SUB-201-v2")
        engine.confirm_same_text(self.store, "SUB-201", 2)
        src2 = sup.source_check_segment(self.store, "SUB-201", 2, DATE)
        self.assertEqual("broadcastable", src2["verdict"])
        body_on_disk = (self.root / "audience/MSG-SUB-201-v2.audience.txt").read_text(encoding="utf-8").strip()
        self.assertEqual("正式新词 v2。", body_on_disk)
        self.assertEqual(engine.sha256_hex("正式新词 v2。"), src2["body_sha256"])

    def test_proofread_slots_are_limited_per_segment_version(self) -> None:
        for seq in ("SUB-301", "SUB-302", "SUB-303"):
            self.broadcast(seq, 1, f"{seq} 正文。")
        sup.designate_segments(self.store, DATE, ["SUB-301", "SUB-302", "SUB-303"], "DESG-SLOTS")
        sup.register_audience(self.store, "AUD-SLOTS", "校位观众", DATE, ["SUB-301", "SUB-302"], "RES-SLOTS")
        for seq in ("SUB-301", "SUB-302", "SUB-303"):
            sup.source_check_segment(self.store, seq, 1, DATE)
        sup.set_slot_capacity(self.store, 2)
        sup.proofread_segment(self.store, "SUB-301", 1)
        sup.proofread_segment(self.store, "SUB-302", 1)

        with self.assertRaises(sup.SimError) as ctx:
            sup.proofread_segment(self.store, "SUB-303", 1)
        self.assertIn("PROOFREAD_SLOTS_EXHAUSTED", str(ctx.exception))

        # Raising capacity after the fact makes the last slot available.
        slots = sup.set_slot_capacity(self.store, 3)
        self.assertEqual(2, slots["used"])
        pr3 = sup.proofread_segment(self.store, "SUB-303", 1)
        self.assertEqual(3, pr3["slot_no"])
        # Same (segment, version) proofread is idempotent and does not consume another slot.
        again = sup.proofread_segment(self.store, "SUB-303", 1)
        self.assertEqual(pr3["record_id"], again["record_id"])
        self.assertEqual(3, sup.load_slots(self.store)["used"])
        with self.assertRaises(sup.SimError):
            sup.set_slot_capacity(self.store, 1)


class TwoSegmentReservationScenarioTest(SupplementTestBase):
    def _build_world(self) -> tuple[str, str, str]:
        t101 = "今晚联播准时开始；馆外补听席同步提供公开文字导览。"
        t102_old = "末段旧词：船队今夜按原航线返航，点灯为号。"
        t102_new = "末段改词：风起转向，船队改走南水道，以三盏灯为号。"
        self.broadcast("SUB-101", 1, t101)
        self.broadcast("SUB-102", 1, t102_old)
        sup.designate_segments(self.store, DATE, ["SUB-101", "SUB-102"], "DESG-MAIN")
        sup.register_audience(self.store, "AUD-REMOTE", "远端观众·阿远", DATE,
                              ["SUB-101", "SUB-102"], "RES-REMOTE", "remote")
        sup.register_audience(self.store, "AUD-WINDOW", "窗口观众·小馆", DATE,
                              ["SUB-101", "SUB-102"], "RES-WINDOW", "window")
        sup.set_slot_capacity(self.store, 3)
        self.ready_segment("SUB-101", 1)
        self.ready_segment("SUB-102", 1)

        # Window audience receives the complete v1 combined guide before the change.
        win1 = sup.assemble_guide(self.store, "AUD-WINDOW", DATE)
        self.assertTrue(win1["complete"])
        win_dlv = sup.deliver_guide(self.store, win1["assembly_id"])
        sup.acknowledge_delivery(self.store, win_dlv["delivery_id"])

        # Near opening the last segment is formally replaced; only new seat sees v2.
        revision = self.root / "revision-SUB-102-v2.txt"
        revision.write_text(t102_new, encoding="utf-8")
        engine.send_message(
            self.store, sequence="SUB-102", version=2, body=t102_new,
            kind="director-revision", body_source=str(revision),
            note="场记备注：仅新席可见的改词备注。",
        )
        Viewer(self.store, "new-1").view("MSG-SUB-102-v2")
        return t101, t102_old, t102_new, win1["assembly_id"]

    def test_remote_partial_then_full_fulfillment_with_honest_shortfall(self) -> None:
        t101, t102_old, t102_new, win_asm_id = self._build_world()

        # New draft lacks source evidence while old seat stays on v1.
        with self.assertRaises(sup.SimError) as ctx:
            engine.confirm_same_text(self.store, "SUB-102", 2)
        self.assertIn("VERSION_SKEW", str(ctx.exception))
        with self.assertRaises(sup.SimError) as ctx:
            sup.source_check_segment(self.store, "SUB-102", 2, DATE)
        self.assertIn("SOURCE_EVIDENCE_INSUFFICIENT", str(ctx.exception))

        # Remote can take the unchanged segment now; assembly is honestly partial.
        asm1 = sup.assemble_guide(self.store, "AUD-REMOTE", DATE)
        self.assertEqual("ASM-AUD-REMOTE-01", asm1["assembly_id"])
        self.assertFalse(asm1["complete"])
        self.assertEqual(["SUB-101-v1"], [f"{s['sequence']}-v{s['version']}" for s in asm1["segments"]])
        excluded = {e["sequence"]: e for e in asm1["excluded"]}
        self.assertEqual("SOURCE_EVIDENCE_INSUFFICIENT", excluded["SUB-102"]["reason"])
        self.assertEqual("v2", excluded["SUB-102"]["current_version"])

        dlv1 = sup.deliver_guide(self.store, asm1["assembly_id"])
        self.assertFalse(dlv1["complete"])
        self.assertTrue(dlv1["shortfall_id"])
        ack1 = sup.acknowledge_delivery(self.store, dlv1["delivery_id"])
        self.assertEqual("AUD-REMOTE", ack1["audience_id"])

        guide1 = self.guide_text("AUD-REMOTE", asm1["assembly_id"])
        self.assertIn("场段编号: SUB-101", guide1)
        self.assertIn(t101, guide1)
        self.assertNotIn("场段编号: SUB-102", guide1)
        self.assertNotIn(t102_new, guide1)
        sf = self.root / f"supplement/outbox/AUD-REMOTE/{dlv1['shortfall_id']}.欠发状态回执.txt"
        self.assertTrue(sf.exists())
        sf_text = sf.read_text(encoding="utf-8")
        self.assertIn("SUB-102", sf_text)
        self.assertIn("SOURCE_EVIDENCE_INSUFFICIENT", sf_text)

        status = sup.order_status(self.store, reservation_id="RES-REMOTE")
        self.assertFalse(status["fulfilled"])
        self.assertEqual("AUD-REMOTE", status["audience_id"])
        self.assertTrue(any(o["sequence"] == "SUB-102" for o in status["outstanding"]))
        partial_delivery = next(d for d in status["deliveries"] if d["delivery_id"] == dlv1["delivery_id"])
        self.assertTrue(partial_delivery["acknowledged"])

        # Restore old seat on the current version, confirm, source-check, use last slot.
        Viewer(self.store, "old-1").view("MSG-SUB-102-v2")
        engine.confirm_same_text(self.store, "SUB-102", 2)
        sup.source_check_segment(self.store, "SUB-102", 2, DATE)
        pr2 = sup.proofread_segment(self.store, "SUB-102", 2)
        self.assertEqual(3, pr2["slot_no"])
        slots = sup.load_slots(self.store)
        self.assertEqual(3, slots["used"])
        self.assertEqual(0, slots["capacity"] - slots["used"])

        # The affected segment is re-proofread at v2 only; SUB-101's PR stays #1.
        asm2 = sup.assemble_guide(self.store, "AUD-REMOTE", DATE)
        self.assertTrue(asm2["complete"])
        self.assertEqual(
            ["SUB-101-v1", "SUB-102-v2"],
            [f"{s['sequence']}-v{s['version']}" for s in asm2["segments"]],
        )
        dlv2 = sup.deliver_guide(self.store, asm2["assembly_id"])
        ack2 = sup.acknowledge_delivery(self.store, dlv2["delivery_id"])

        guide2 = self.guide_text("AUD-REMOTE", asm2["assembly_id"])
        self.assertIn("场段编号: SUB-102", guide2)
        self.assertIn("版次编号: v2", guide2)
        self.assertIn(t102_new, guide2)
        self.assertNotIn(t102_old, guide2)

        status2 = sup.order_status(self.store, reservation_id="RES-REMOTE")
        self.assertTrue(status2["fulfilled"])
        self.assertEqual(dlv2["delivery_id"], status2["fulfillment_delivery_id"])
        self.assertIsNotNone(status2["fulfilled_at"])
        rows = {s["sequence"]: s for s in status2["segments"]}
        self.assertEqual(["v1"], rows["SUB-101"]["acknowledged_versions"])
        self.assertEqual(["v2"], rows["SUB-102"]["acknowledged_versions"])
        self.assertEqual([], status2["outstanding"])

        # Signed delivery + audience ack verify with their respective keys.
        delivery_doc = self.store.read_json(self.root / dlv2["_delivery_path"])
        ack_doc = self.store.read_json(self.root / ack2["_ack_path"])
        self.assertTrue(verify_doc(delivery_doc, self.store.public_for("supplement")))
        aud_ring = json.loads((self.root / "supplement/registry/audience-keyring.json").read_text(encoding="utf-8"))
        self.assertTrue(verify_doc(ack_doc, aud_ring["audiences"]["AUD-REMOTE"]))

        # Old assemblies re-verify; the v1 window assembly from before replacement too.
        for asm_id in ("ASM-AUD-REMOTE-01", asm2["assembly_id"], win_asm_id):
            result = sup.reverify_assembly(self.store, asm_id)
            self.assertTrue(result["valid"], asm_id)
        guide_verify = sup.verify_guide_file(self.store, str(self.root / dlv2["outbox_path"]))
        self.assertTrue(guide_verify["valid"])

        # Existing broadcast proof for the superseded v1 and old receipt remain valid.
        old_proof = self.root / "access/proofs/MSG-SUB-102-v1.same-text.proof.json"
        old_result = engine.verify_saved_proof(self.store, old_proof)
        self.assertTrue(old_result["valid"])
        old_receipt = self.root / "seats/old-1/receipts/MSG-SUB-102-v1.receipt.json"
        self.assertTrue(old_receipt.exists())
        self.assertTrue(verify_doc(self.store.read_json(old_receipt), self.store.public_for("old-1")))

    def test_revoking_one_segment_keeps_it_out_of_combined_mail(self) -> None:
        self._build_world()
        # Revoke only the window audience's SUB-102 right after the v2 recovery arc.
        Viewer(self.store, "old-1").view("MSG-SUB-102-v2")
        engine.confirm_same_text(self.store, "SUB-102", 2)
        self.ready_segment("SUB-102", 2)
        sup.revoke_entitlement(self.store, "AUD-WINDOW", DATE, "SUB-102", "观众当日退订末段")

        asm = sup.assemble_guide(self.store, "AUD-WINDOW", DATE)
        self.assertEqual(["SUB-101"], [s["sequence"] for s in asm["segments"]])
        reason = {e["sequence"]: e["reason"] for e in asm["excluded"]}
        self.assertEqual("ENTITLEMENT_REVOKED", reason["SUB-102"])
        dlv = sup.deliver_guide(self.store, asm["assembly_id"])
        sup.acknowledge_delivery(self.store, dlv["delivery_id"])
        guide = self.guide_text("AUD-WINDOW", asm["assembly_id"])
        self.assertIn("场段编号: SUB-101", guide)
        self.assertNotIn("场段编号: SUB-102", guide)
        self.assertNotIn("风起转向，船队改走南水道", guide)
        self.assertIn("ENTITLEMENT_REVOKED", guide)

        status = sup.order_status(self.store, audience_id="AUD-WINDOW")
        row = next(s for s in status["segments"] if s["sequence"] == "SUB-102")
        self.assertEqual("revoked", row["entitlement"])
        self.assertTrue(any(o["sequence"] == "SUB-102" and o["reason"] == "ENTITLEMENT_REVOKED"
                            for o in status["outstanding"]))

    def test_delivery_recheck_blocks_mailing_an_assembly_after_late_revocation(self) -> None:
        for seq, text in (("SUB-401", "甲段。"), ("SUB-402", "乙段。")):
            self.broadcast(seq, 1, text)
        sup.designate_segments(self.store, DATE, ["SUB-401", "SUB-402"], "DESG-REV")
        sup.register_audience(self.store, "AUD-REV", "撤权观众", DATE,
                              ["SUB-401", "SUB-402"], "RES-REV")
        sup.set_slot_capacity(self.store, 2)
        self.ready_segment("SUB-401")
        self.ready_segment("SUB-402")
        asm = sup.assemble_guide(self.store, "AUD-REV", DATE)
        self.assertTrue(asm["complete"])

        sup.revoke_entitlement(self.store, "AUD-REV", DATE, "SUB-402", "临发前撤权")
        with self.assertRaises(sup.SimError) as ctx:
            sup.deliver_guide(self.store, asm["assembly_id"])
        self.assertIn("ENTITLEMENT_REVOKED", str(ctx.exception))
        # No delivery record / outbox file must have been produced.
        delivery_dir = self.root / "supplement/deliveries/AUD-REV"
        self.assertFalse(delivery_dir.exists() and list(delivery_dir.glob("DEL-*")))
        out_guide = self.root / "supplement/outbox/AUD-REV" / f"GUIDE-{asm['guide_id']}.guide.txt"
        self.assertFalse(out_guide.exists())

    def test_require_complete_refuses_partial_order(self) -> None:
        self.broadcast("SUB-501", 1, "只有一段就绪。")
        sup.designate_segments(self.store, DATE, ["SUB-501", "SUB-502"], "DESG-INC")
        sup.register_audience(self.store, "AUD-INC", "整单观众", DATE,
                              ["SUB-501", "SUB-502"], "RES-INC")
        sup.set_slot_capacity(self.store, 2)
        self.ready_segment("SUB-501")
        with self.assertRaises(sup.SimError) as ctx:
            sup.assemble_guide(self.store, "AUD-INC", DATE, require_complete=True)
        self.assertIn("ASSEMBLY_INCOMPLETE", str(ctx.exception))


class SupplementCliTest(SupplementTestBase):
    def test_cli_json_status_slots_and_rejection_exit_code(self) -> None:
        report = self.desk_json("status")
        self.assertEqual("supplement/desk-status/v1", report["schema"])
        slots = self.desk_json("slots", "--capacity", "2")
        self.assertEqual(2, slots["capacity"])
        self.assertEqual(0, slots["used"])
        # source-check for a segment that was never broadcast exits 2 with code.
        self.desk_fail("SOURCE_EVIDENCE_INSUFFICIENT", "source-check", "--segment", "NOPE", "--version", "1")
        # desk-init is idempotent-ish and reports the role keys.
        code = self.desk_rc("desk-init")
        self.assertEqual(0, code)
        self.assertTrue((self.root / "supplement" / "source").is_dir())

    def test_cli_revoke_and_assemble_json_roundtrip(self) -> None:
        self.broadcast("SUB-601", 1, "CLI 段正文。")
        sup.designate_segments(self.store, DATE, ["SUB-601"], "DESG-CLI")
        self.desk_rc("register", "--audience", "AUD-CLI", "--name", "CLI 观众",
                     "--date", DATE, "--segments", "SUB-601", "--reservation-id", "RES-CLI")
        self.desk_rc("slots", "--capacity", "1")
        self.desk_rc("source-check", "--segment", "SUB-601", "--version", "1", "--date", DATE)
        self.desk_rc("proofread", "--segment", "SUB-601", "--version", "1")
        asm = self.desk_json("assemble", "--audience", "AUD-CLI", "--date", DATE)
        self.assertTrue(asm["complete"])
        self.assertEqual("SUB-601", asm["segments"][0]["sequence"])
        self.assertEqual(1, asm["segments"][0]["version"])
        delivered = self.desk_json("deliver", "--assembly", asm["assembly_id"])
        self.assertEqual("AUD-CLI", delivered["audience_id"])
        ack = self.desk_json("ack", "--delivery", delivered["delivery_id"])
        self.assertEqual(delivered["delivery_id"], ack["delivery_id"])
        status = self.desk_json("status", "--reservation", "RES-CLI")
        self.assertTrue(status["fulfilled"])


class ShippedDemoScriptTest(unittest.TestCase):
    """The shipped supplement_demo.sh must pass from a clean workspace checkout."""

    def test_supplement_demo_script_passes(self) -> None:
        workspace = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            ["bash", str(workspace / "supplement_demo.sh")],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=420,
        )
        self.assertEqual(
            0, proc.returncode,
            msg=f"supplement_demo.sh failed:\nSTDOUT tail:\n{proc.stdout[-4000:]}\nSTDERR:\n{proc.stderr[-4000:]}",
        )
        root = workspace / "runtime/supplement"
        self.assertTrue((root / "supplement/assemblies").exists())
        guides = list((root / "supplement/guides").glob("GUIDE-*.txt"))
        self.assertGreaterEqual(len(guides), 4)
        outbox_guides = list((root / "supplement/outbox").rglob("GUIDE-*.guide.txt"))
        self.assertGreaterEqual(len(outbox_guides), 4)
        acks = list((root / "supplement/deliveries").rglob("*.ack.json"))
        self.assertGreaterEqual(len(acks), 4)
        # The revoked-window combined guide must not carry SUB-102.
        win2 = root / "supplement/outbox/AUD-WINDOW-01/GUIDE-ASM-AUD-WINDOW-01-02.guide.txt"
        self.assertTrue(win2.exists())
        text = win2.read_text(encoding="utf-8")
        self.assertNotIn("场段编号: SUB-102", text)
        self.assertIn("ENTITLEMENT_REVOKED", text)


class RelayEvidenceSourceTest(SupplementTestBase):
    """The source gate also accepts a turntable segment-conversion handover proof."""

    def test_supplement_guide_can_be_sourced_from_relay_handover_proof(self) -> None:
        self.sim_rc("negotiate", "--consent", str(self.root / CONSENT_RELAY))
        body = "转台补听段正文：导播改词后慢些收网。"
        note = "@relay 方音：{DY-01}；{DY-02}。\n@duty 仅当班看见，不能进入旧席或观众稿。"
        engine.send_message(
            self.store, sequence="SUB-701", version=1, body=body, note=note,
            kind="director-revision",
        )
        engine.process_turntable_job(self.store, "JOB-MSG-SUB-701-v1")
        Viewer(self.store, "new-1").view("MSG-SUB-701-v1")
        Viewer(self.store, "old-1").view("MSG-SUB-701-v1")
        engine.confirm_relay_handover(self.store, "SUB-701", 1)

        src = sup.source_check_segment(self.store, "SUB-701", 1, DATE)
        self.assertEqual("broadcastable", src["verdict"])
        self.assertEqual("relay-handover-accounting/v1", src["proof_type"])
        self.assertEqual(engine.sha256_hex(body), src["body_sha256"])
        self.assertTrue(verify_doc(src, self.store.public_for("source")))

        sup.designate_segments(self.store, DATE, ["SUB-701"], "DESG-RELAY")
        sup.register_audience(self.store, "AUD-RELAY", "转台场观众", DATE,
                              ["SUB-701"], "RES-RELAY", "window")
        sup.set_slot_capacity(self.store, 1)
        sup.proofread_segment(self.store, "SUB-701", 1)
        asm = sup.assemble_guide(self.store, "AUD-RELAY", DATE)
        self.assertTrue(asm["complete"])
        dlv = sup.deliver_guide(self.store, asm["assembly_id"])
        sup.acknowledge_delivery(self.store, dlv["delivery_id"])

        guide = self.guide_text("AUD-RELAY", asm["assembly_id"])
        self.assertIn(body, guide)
        # The public guide carries the audience-visible body bound by the relay
        # chain, not the turntable's old-terminal wrapper or duty notes.
        self.assertNotIn("【旧式播稿】", guide)
        self.assertNotIn("仅当班看见", guide)
        self.assertNotIn("@duty", guide)
        result = sup.reverify_assembly(self.store, asm["assembly_id"])
        self.assertTrue(result["valid"])


if __name__ == "__main__":
    unittest.main()
