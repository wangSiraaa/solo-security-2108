"""馆外补听席：公开文字导览的资格、来源核验、逐段校读、拼接、送达与回执。

本模块在联播模拟根目录（``--root``）之内新增独立的 ``supplement/`` 状态区，
复用联播程序已经保存的实际显示稿、两席查看回单与同文/转台证明。

采用的流程（任务允许二选一，此处选定方案二）：

* 按场段（sequence）独立做来源对照与人工校读，每个 ``(场段, 版本)`` 占用一个
  当晚有限的“单段校位”；
* 现场拼接时只收录“当前有已验证来源证明 + 同版校读记录 + 观众当日有资格”的版次；
* 某段被正式换词后，只需对受影响的新版次重新来源核验/校读，未换的段不重校；
* 预约内场段未到齐时，观众先拿到已就绪段的导览与真实欠发状态回执；
* 每份拼接记录都是签名、不可变、可重验的历史记录；旧拼接不被新换词覆盖。

来源红线：来源岗只接受联播程序依据真实显示回单与本场会话约定签发的证明
（``same-text`` 或 ``relay-handover``）。便签、``duty/`` 当班备注、新席备注
渲染、以及旧席从未实际显示的修订，都不会被本模块读取为来源。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ed25519, engine
from .common import SimError, Store, now_iso, sha256_hex, sign_doc, verify_doc

SCENE = engine.SCENE
SUPERVISOR = engine.SUPERVISOR
SUPPLEMENT_ROLE = "supplement"
SOURCE_ROLE = "source"
PROOFREADER_ROLE = "proofreader"
DEFAULT_REVIEWER = "人工校读员-沈"

# 来源/资格原因码（同时出现在拼接排除项与欠发回执中）。
REASON_SOURCE_INSUFFICIENT = "SOURCE_EVIDENCE_INSUFFICIENT"
REASON_NOT_PROOFREAD = "NOT_PROOFREAD"
REASON_HASH_MISMATCH = "COMPONENT_HASH_MISMATCH"
REASON_ENTITLEMENT_REVOKED = "ENTITLEMENT_REVOKED"
REASON_NO_ENTITLEMENT = "NO_ENTITLEMENT"
REASON_SLOTS_EXHAUSTED = "PROOFREAD_SLOTS_EXHAUSTED"
REASON_ALREADY_DELIVERED = "ALREADY_DELIVERED_WITH_ACK"

SCHEMA_DESIGNATION = "supplement/designation/v1"
SCHEMA_AUDIENCE = "supplement/audience-registration/v1"
SCHEMA_RESERVATION = "supplement/reservation/v1"
SCHEMA_LEDGER = "supplement/entitlement-ledger/v1"
SCHEMA_SOURCE_CHECK = "supplement/source-check/v1"
SCHEMA_SLOTS = "supplement/proofreading-slots/v1"
SCHEMA_PROOFREAD = "supplement/proofread-record/v1"
SCHEMA_ASSEMBLY = "supplement/assembly/v1"
SCHEMA_SHORTFALL = "supplement/shortfall-notice/v1"
SCHEMA_DELIVERY = "supplement/delivery/v1"
SCHEMA_ACK = "supplement/delivery-ack/v1"

FLOW_PER_SEGMENT = "per-segment-independent-proofreading/v1"

# 明确不得作为补听来源的旁证（写进每份来源核验单，便于审计）。
EXCLUDED_SOURCES = [
    "sticky-notes(便签/随手条)",
    "duty/*.duty-note.txt(当班场记备注)",
    "新席屏幕中的 --NOTE-- 备注渲染",
    "旧席未实际显示、因而没有该版本签名回单的修订稿",
]


# ---------------------------------------------------------------------------
# 状态目录与角色钥匙
# ---------------------------------------------------------------------------

class SupplementDesk:
    """``supplement/`` 目录布局与小文件 IO。"""

    def __init__(self, store: Store):
        self.store = store
        self.root = store.root / "supplement"
        self.plan_dir = self.root / "plan" / "designations"
        self.audience_dir = self.root / "registry" / "audiences"
        self.reservation_dir = self.root / "registry" / "reservations"
        self.ledger_dir = self.root / "entitlements"
        self.source_dir = self.root / "source"
        self.proofread_dir = self.root / "proofread" / "records"
        self.slots_path = self.root / "proofread" / "slots.json"
        self.slot_log = self.root / "proofread" / "slot-ledger.jsonl"
        self.assembly_dir = self.root / "assemblies"
        self.guide_dir = self.root / "guides"
        self.delivery_root = self.root / "deliveries"
        self.outbox_root = self.root / "outbox"
        self.shortfall_dir = self.root / "shortfalls"
        self.audience_key_dir = self.root / "private" / "audience-keys"
        self.audience_keyring = self.root / "registry" / "audience-keyring.json"
        self.audit_dir = self.root / "audit"

    def ensure(self) -> "SupplementDesk":
        for p in (
            self.root,
            self.plan_dir,
            self.audience_dir,
            self.reservation_dir,
            self.ledger_dir,
            self.source_dir,
            self.proofread_dir,
            self.assembly_dir,
            self.guide_dir,
            self.delivery_root,
            self.outbox_root,
            self.shortfall_dir,
            self.audience_key_dir,
            self.audit_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)
        try:
            self.audience_key_dir.chmod(0o700)
        except OSError:
            pass
        _ensure_role_keys(self.store)
        return self

    def delivery_dir(self, audience_id: str) -> Path:
        p = self.delivery_root / audience_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def outbox_dir(self, audience_id: str) -> Path:
        p = self.outbox_root / audience_id
        p.mkdir(parents=True, exist_ok=True)
        return p


def desk(store: Store) -> SupplementDesk:
    return SupplementDesk(store).ensure()


def _ensure_role_keys(store: Store) -> None:
    """补听席/来源岗/校读席各自持有独立签名钥匙，并加入可信钥匙串。"""
    ring = store.keyring()
    keys = ring.setdefault("keys", {})
    changed = False
    for name in (SUPPLEMENT_ROLE, SOURCE_ROLE, PROOFREADER_ROLE):
        key_file = store.private_keys_dir / f"{name}.key.json"
        if key_file.exists():
            keys[name] = store.key(name)["public_hex"]
        else:
            _, pub = store.save_key(name)
            keys[name] = pub
            changed = True
    if changed or not store.keyring_file.exists():
        store.write_json(store.keyring_file, ring)


def _rel(root: Path, path: Path) -> str:
    return str(path.resolve().relative_to(root.resolve()))


def _read_signed(path: Path, public_hex: str, what: str) -> Dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not verify_doc(doc, public_hex):
        raise SimError(f"{what} 签名无效: {path}")
    return doc


def _append_jsonl(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(doc, ensure_ascii=False, sort_keys=True) + "\n")


# ---------------------------------------------------------------------------
# 场记指定补听素材
# ---------------------------------------------------------------------------

def designate_segments(
    store: Store,
    date: str,
    segments: List[str],
    designation_id: Optional[str] = None,
) -> Dict[str, Any]:
    d = desk(store)
    seqs = [s.strip() for s in segments if s and s.strip()]
    if not seqs:
        raise SimError("场记指定的补听素材场段不能为空")
    if len(set(seqs)) != len(seqs):
        raise SimError(f"指定单中场段重复: {seqs}")
    did = designation_id or f"DESG-{date.replace('-', '')}-{len(list(d.plan_dir.glob('DESG-*.json'))) + 1:02d}"
    path = d.plan_dir / f"{did}.designation.json"
    if path.exists():
        raise SimError(f"场记指定单已存在，不能覆盖: {did}")
    doc: Dict[str, Any] = {
        "schema": SCHEMA_DESIGNATION,
        "designation_id": did,
        "scene_id": SCENE,
        "date": date,
        "supervisor": SUPERVISOR,
        "segments": [
            {"order": i + 1, "sequence": seq, "material_role": "supplement-listening-material"}
            for i, seq in enumerate(seqs)
        ],
        "designated_at": now_iso(),
        "rule": (
            "场记只指定场段；每个场段实际采用哪个版次，由来源岗依据真实显示回单与"
            "本场会话约定证明决定，补听席不得从便签/备注/未显示修订取文"
        ),
    }
    signed = sign_doc(doc, store.key("supervisor")["secret_hex"])
    store.write_json(path, signed)
    engine.append_audit(
        store,
        SUPERVISOR,
        "supplement-designation",
        designation_id=did,
        date=date,
        segments=seqs,
        path=_rel(store.root, path),
    )
    return signed


def load_designation(store: Store, designation_id: str) -> Dict[str, Any]:
    d = SupplementDesk(store)
    path = d.plan_dir / f"{designation_id}.designation.json"
    if not path.exists():
        raise SimError(f"找不到场记指定单: {designation_id}")
    return _read_signed(path, store.public_for("supervisor"), "场记指定单")


# ---------------------------------------------------------------------------
# 已登记观众、已售预约与当日逐段资格
# ---------------------------------------------------------------------------

def _audience_key(store: Store, aid: str) -> Tuple[str, str]:
    d = desk(store)
    kp = d.audience_key_dir / f"{aid}.key.json"
    if kp.exists():
        key = store.read_json(kp)
        return key["secret_hex"], key["public_hex"]
    secret = ed25519.generate_secret_key()
    pub = ed25519.public_key(secret)
    store.write_json(
        kp,
        {"name": f"audience:{aid}", "audience_id": aid, "secret_hex": secret.hex(), "public_hex": pub.hex()},
        private=True,
    )
    ring_path = d.audience_keyring
    ring = store.read_json(ring_path) if ring_path.exists() else {
        "schema": "supplement/audience-keyring/v1",
        "delivery": "登记观众钥匙由预约登记/观众签收环节模拟持有",
        "audiences": {},
    }
    ring.setdefault("audiences", {})[aid] = pub.hex() if isinstance(pub, bytes) else pub
    store.write_json(ring_path, ring)
    return secret.hex(), pub.hex() if isinstance(pub, bytes) else pub


def register_audience(
    store: Store,
    audience_id: str,
    display_name: str,
    date: str,
    segments: List[str],
    reservation_id: Optional[str] = None,
    channel: str = "remote",
) -> Dict[str, Any]:
    d = desk(store)
    aid = audience_id.strip()
    seqs = [s.strip() for s in segments if s and s.strip()]
    if not aid or not seqs:
        raise SimError("观众编号与预约场段均不能为空")
    if channel not in ("remote", "window"):
        raise SimError("投递通道只能是 remote(远端) 或 window(补听窗口)")
    aud_path = d.audience_dir / f"{aid}.audience.json"
    if aud_path.exists():
        raise SimError(f"观众已登记，不能重复登记: {aid}")
    _, pub_hex = _audience_key(store, aid)

    aud_doc: Dict[str, Any] = {
        "schema": SCHEMA_AUDIENCE,
        "audience_id": aid,
        "display_name": display_name,
        "channel": channel,
        "public_hex": pub_hex,
        "registered_at": now_iso(),
        "delivery": "已登记观众名册/钥匙经模拟可信通道交馆外补听席",
    }
    store.write_json(aud_path, sign_doc(aud_doc, store.key(SUPPLEMENT_ROLE)["secret_hex"]))

    rid = reservation_id or f"RES-{date.replace('-', '')}-{aid}"
    res_path = d.reservation_dir / f"{rid}.reservation.json"
    if res_path.exists():
        raise SimError(f"补听预约已存在: {rid}")
    res_doc: Dict[str, Any] = {
        "schema": SCHEMA_RESERVATION,
        "reservation_id": rid,
        "audience_id": aid,
        "display_name": display_name,
        "date": date,
        "scene_id": SCENE,
        "channel": channel,
        "segments": seqs,
        "segment_count": len(seqs),
        "sale": "sold-supplement-listening-reservation",
        "status": "sold",
        "sold_at": now_iso(),
        "note": "同一份已售补听预约可含多个场段；资格按场段独立管理",
    }
    store.write_json(res_path, sign_doc(res_doc, store.key(SUPPLEMENT_ROLE)["secret_hex"]))

    ledger_doc: Dict[str, Any] = {
        "schema": SCHEMA_LEDGER,
        "audience_id": aid,
        "display_name": display_name,
        "date": date,
        "reservation_id": rid,
        "updated_at": now_iso(),
        "segments": {
            seq: {
                "state": "granted",
                "since": now_iso(),
                "reservation_id": rid,
                "reason": "预约已售，当日该场段补听权有效",
            }
            for seq in seqs
        },
    }
    ledger_path = d.ledger_dir / f"{aid}.ledger.json"
    store.write_json(ledger_path, sign_doc(ledger_doc, store.key(SUPPLEMENT_ROLE)["secret_hex"]))
    _append_jsonl(
        d.ledger_dir / "events.jsonl",
        {
            "at": now_iso(),
            "actor": SUPPLEMENT_ROLE,
            "action": "entitlement-granted-batch",
            "audience_id": aid,
            "reservation_id": rid,
            "date": date,
            "segments": seqs,
        },
    )
    engine.append_audit(
        store,
        SUPPLEMENT_ROLE,
        "audience-registered",
        audience_id=aid,
        reservation_id=rid,
        date=date,
        segments=seqs,
        channel=channel,
    )
    return {
        "audience": aud_doc,
        "reservation": res_doc,
        "ledger": ledger_doc,
        "audience_path": str(aud_path.relative_to(store.root)),
        "reservation_path": str(res_path.relative_to(store.root)),
        "ledger_path": str(ledger_path.relative_to(store.root)),
    }


def load_audience(store: Store, audience_id: str) -> Dict[str, Any]:
    d = SupplementDesk(store)
    path = d.audience_dir / f"{audience_id}.audience.json"
    if not path.exists():
        raise SimError(f"观众未登记: {audience_id}")
    return _read_signed(path, store.public_for(SUPPLEMENT_ROLE), "观众登记")


def load_reservation(store: Store, reservation_id: str) -> Dict[str, Any]:
    d = SupplementDesk(store)
    path = d.reservation_dir / f"{reservation_id}.reservation.json"
    if not path.exists():
        raise SimError(f"找不到补听预约: {reservation_id}")
    return _read_signed(path, store.public_for(SUPPLEMENT_ROLE), "补听预约")


def load_ledger(store: Store, audience_id: str) -> Dict[str, Any]:
    d = SupplementDesk(store)
    path = d.ledger_dir / f"{audience_id}.ledger.json"
    if not path.exists():
        raise SimError(f"观众 {audience_id} 没有当日资格台账")
    return _read_signed(path, store.public_for(SUPPLEMENT_ROLE), "资格台账")


def _update_ledger(store: Store, ledger: Dict[str, Any]) -> Dict[str, Any]:
    d = SupplementDesk(store)
    ledger = {k: v for k, v in ledger.items() if k != "signature"}
    ledger["updated_at"] = now_iso()
    signed = sign_doc(ledger, store.key(SUPPLEMENT_ROLE)["secret_hex"])
    store.write_json(d.ledger_dir / f"{ledger['audience_id']}.ledger.json", signed)
    return signed


def revoke_entitlement(
    store: Store, audience_id: str, date: str, sequence: str, reason: str
) -> Dict[str, Any]:
    ledger = load_ledger(store, audience_id)
    if ledger.get("date") != date:
        raise SimError(f"资格台账日期 {ledger.get('date')} 与操作日期 {date} 不一致")
    seg = ledger.get("segments", {}).get(sequence)
    if seg is None:
        raise SimError(f"{audience_id} 的预约不含场段 {sequence}，不能对其撤权")
    if seg.get("state") == "revoked":
        raise SimError(f"场段 {sequence} 的补听权已是撤销状态，不重复撤权")
    ledger["segments"][sequence] = {
        "state": "revoked",
        "revoked_at": now_iso(),
        "reservation_id": seg.get("reservation_id"),
        "reason": reason or "现场资格调整",
        "previous_state": seg.get("state", "granted"),
    }
    updated = _update_ledger(store, ledger)
    d = SupplementDesk(store)
    _append_jsonl(
        d.ledger_dir / "events.jsonl",
        {
            "at": now_iso(),
            "actor": SUPPLEMENT_ROLE,
            "action": "entitlement-revoked",
            "audience_id": audience_id,
            "date": date,
            "sequence": sequence,
            "reason": reason,
        },
    )
    engine.append_audit(
        store,
        SUPPLEMENT_ROLE,
        "entitlement-revoked",
        audience_id=audience_id,
        date=date,
        sequence=sequence,
        reason=reason,
    )
    return updated


def grant_entitlement(
    store: Store, audience_id: str, date: str, sequence: str, reason: str = "补权恢复"
) -> Dict[str, Any]:
    ledger = load_ledger(store, audience_id)
    if ledger.get("date") != date:
        raise SimError(f"资格台账日期 {ledger.get('date')} 与操作日期 {date} 不一致")
    if sequence not in ledger.get("segments", {}):
        raise SimError(f"{audience_id} 的预约不含场段 {sequence}")
    ledger["segments"][sequence] = {
        "state": "granted",
        "since": now_iso(),
        "reservation_id": ledger["segments"][sequence].get("reservation_id"),
        "reason": reason,
    }
    updated = _update_ledger(store, ledger)
    engine.append_audit(
        store,
        SUPPLEMENT_ROLE,
        "entitlement-granted",
        audience_id=audience_id,
        date=date,
        sequence=sequence,
        reason=reason,
    )
    return updated


# ---------------------------------------------------------------------------
# 来源岗：只依据真实显示回单 + 本场约定证明
# ---------------------------------------------------------------------------

def _resolve_verified_proof(
    store: Store, sequence: str, version: int
) -> Tuple[Dict[str, Any], Path, Dict[str, Any], str]:
    message_id = f"MSG-{sequence}-v{version}"
    direct = store.proofs_dir / f"{message_id}.same-text.proof.json"
    relay = store.proofs_dir / f"{message_id}.relay-handover.proof.json"
    if direct.exists():
        proof_path, proof_type = direct, "same-text-confirmation/v1"
    elif relay.exists():
        proof_path, proof_type = relay, "relay-handover-accounting/v1"
    else:
        raise SimError(
            f"{REASON_SOURCE_INSUFFICIENT}: 找不到 {message_id} 的同文/转台交接证明；"
            "两席尚未就该版完成真实显示与核对（常见原因：旧席仍停留在上一版）。"
            "便签、场记/新席备注、旧席未实际显示的修订不得作为来源证据"
        )
    verification = engine.verify_saved_proof(store, proof_path)
    proof = store.read_json(proof_path)
    if proof.get("proof_type") != proof_type:
        raise SimError(f"证明类型与文件名不符: {proof_path.name}")
    return proof, proof_path, verification, message_id


def _authoritative_body(store: Store, proof: Dict[str, Any], message_id: str) -> Tuple[str, str]:
    """返回公开正文与其规范摘要；只取联播观众可见稿归宿/证明正文。"""
    if proof.get("proof_type") == "same-text-confirmation/v1":
        body = proof["body_text"]
        if sha256_hex(body) != proof["body_sha256"]:
            raise SimError("同文证明正文摘要不自洽")
        body_file = store.audience_dir / f"{message_id}.audience.txt"
        if body_file.exists():
            on_disk = body_file.read_text(encoding="utf-8").rstrip("\r\n")
            if on_disk != body:
                raise SimError("audience/ 显示稿正文与同文证明正文不一致")
        return body, proof["body_sha256"]
    # relay：以观众可见稿文件为准，并用新席回单/转台证明摘要绑定。
    body_file = store.audience_dir / f"{message_id}.audience.txt"
    if not body_file.exists():
        raise SimError(f"缺少观众可见稿: {body_file}")
    body = body_file.read_text(encoding="utf-8").rstrip("\r\n")
    body_hash = sha256_hex(body)
    new_r = next(r for r in proof["receipts"].values() if r.get("receipt_type") == "new-view-report/v1")
    if new_r["displayed_body_sha256"] != body_hash:
        raise SimError("转台交接证明中的新席正文摘要与观众可见稿不符")
    return body, body_hash


def source_check_segment(
    store: Store, sequence: str, version: int, date: Optional[str] = None
) -> Dict[str, Any]:
    d = desk(store)
    check_id = f"SRC-{sequence}-v{version}"
    out_path = d.source_dir / f"{check_id}.source-check.json"
    if out_path.exists():
        existing = _read_signed(out_path, store.public_for(SOURCE_ROLE), "来源核验单")
        if existing.get("verdict") == "broadcastable":
            return existing

    proof, proof_path, verification, message_id = _resolve_verified_proof(store, sequence, version)

    # 必须绑定“本场约定”：当前活动会话有效且证明属于该会话。
    pointer = store.active_pointer()
    if pointer is None or not pointer.get("convention_valid"):
        raise SimError(
            f"{REASON_SOURCE_INSUFFICIENT}: 本场没有有效会话约定；"
            "旧证明可独立验证，但不能作为本场补听版次来源"
        )
    if proof.get("session_id") != pointer["active_session_id"]:
        raise SimError(
            f"{REASON_SOURCE_INSUFFICIENT}: {message_id} 的证明属于 "
            f"{proof.get('session_id')}，当前本场会话为 {pointer['active_session_id']}；"
            "会话重建后须在新约定下重新显示/核对"
        )

    body, body_hash = _authoritative_body(store, proof, message_id)

    receipt_refs: Dict[str, Any] = {}
    for seat_id, receipt in proof["receipts"].items():
        receipt_path = store.seat_receipts(seat_id) / f"{message_id}.receipt.json"
        if not receipt_path.exists():
            raise SimError(f"证明引用的回单文件缺失: {receipt_path}")
        receipt_refs[seat_id] = {
            "receipt_type": receipt.get("receipt_type"),
            "session_id": receipt.get("session_id"),
            "receipt_file": _rel(store.root, receipt_path),
            "receipt_sha256": sha256_hex(receipt_path.read_bytes()),
            "displayed_body_sha256": receipt.get("displayed_body_sha256"),
            "note_endorsed": receipt.get("note_endorsed"),
        }

    doc: Dict[str, Any] = {
        "schema": SCHEMA_SOURCE_CHECK,
        "check_id": check_id,
        "verdict": "broadcastable",
        "checker_role": SOURCE_ROLE,
        "checked_at": now_iso(),
        "date": date,
        "scene_id": proof["scene_id"],
        "session_id": proof["session_id"],
        "profile": proof.get("profile"),
        "sequence": sequence,
        "version": version,
        "message_id": message_id,
        "proof_type": proof["proof_type"],
        "proof_path": _rel(store.root, proof_path),
        "proof_sha256": sha256_hex(proof_path.read_bytes()),
        "proof_verification_checks": [c["name"] for c in verification["checks"] if c.get("ok", True)],
        "body_sha256": body_hash,
        "body_char_count": len(body),
        "receipts": receipt_refs,
        "evidence_rule": (
            "仅依据联播程序保存的实际显示稿、两席签名查看回单与本场会话约定签发的证明；"
            "证明已经过签名/摘要/会话/名册校验"
        ),
        "excluded_sources": EXCLUDED_SOURCES,
        "not_consulted": ["便签文件", "duty 备注文件", "新席备注段", "无回单的旧席修订稿"],
    }
    signed = sign_doc(doc, store.key(SOURCE_ROLE)["secret_hex"])
    store.write_json(out_path, signed)
    engine.append_audit(
        store,
        SOURCE_ROLE,
        "supplement-source-check",
        check_id=check_id,
        sequence=sequence,
        version=version,
        verdict="broadcastable",
        proof_path=doc["proof_path"],
        body_sha256=body_hash,
    )
    return signed


def load_source_check(store: Store, sequence: str, version: int) -> Dict[str, Any]:
    d = SupplementDesk(store)
    path = d.source_dir / f"SRC-{sequence}-v{version}.source-check.json"
    if not path.exists():
        raise SimError(f"来源岗尚未核验 {sequence} v{version}")
    return _read_signed(path, store.public_for(SOURCE_ROLE), "来源核验单")


# ---------------------------------------------------------------------------
# 当晚有限的人工校读位（按场段/版次独立占用）
# ---------------------------------------------------------------------------

def set_slot_capacity(store: Store, capacity: int) -> Dict[str, Any]:
    d = desk(store)
    if capacity < 0:
        raise SimError("校读位容量不能为负")
    if d.slots_path.exists():
        state = _read_signed(d.slots_path, store.public_for(SUPPLEMENT_ROLE), "校读位台账")
        if capacity < int(state.get("used", 0)):
            raise SimError(f"校位容量 {capacity} 小于已占用校位 {state['used']}")
    else:
        state = {
            "schema": SCHEMA_SLOTS,
            "capacity": 0,
            "used": 0,
            "records": [],
            "created_at": now_iso(),
        }
    state["capacity"] = capacity
    state["updated_at"] = now_iso()
    signed = sign_doc({k: v for k, v in state.items() if k != "signature"}, store.key(SUPPLEMENT_ROLE)["secret_hex"])
    store.write_json(d.slots_path, signed)
    engine.append_audit(store, SUPPLEMENT_ROLE, "proofread-slots-configured", capacity=capacity, used=signed["used"])
    return signed


def load_slots(store: Store) -> Dict[str, Any]:
    d = SupplementDesk(store)
    if not d.slots_path.exists():
        return {"schema": SCHEMA_SLOTS, "capacity": 0, "used": 0, "records": []}
    return _read_signed(d.slots_path, store.public_for(SUPPLEMENT_ROLE), "校读位台账")


def proofread_segment(
    store: Store, sequence: str, version: int, reviewer: str = DEFAULT_REVIEWER
) -> Dict[str, Any]:
    d = desk(store)
    pr_id = f"PR-{sequence}-v{version}"
    rec_path = d.proofread_dir / f"{pr_id}.proofread.json"
    if rec_path.exists():
        return _read_signed(rec_path, store.public_for(PROOFREADER_ROLE), "校读记录")

    src = load_source_check(store, sequence, version)
    if src.get("verdict") != "broadcastable":
        raise SimError(f"{src.get('check_id')} 未给出可播结论，不能校读")

    slots = load_slots(store)
    if not d.slots_path.exists():
        raise SimError("当晚人工校读位容量尚未登记；请先运行 slots --capacity N")
    if int(slots.get("used", 0)) >= int(slots.get("capacity", 0)):
        raise SimError(
            f"{REASON_SLOTS_EXHAUSTED}: 当晚 {slots['capacity']} 个单段人工校位已用尽"
            f"（已占用 {slots['used']}）；按场段独立流程，新版次只能排队等下一个校位，"
            "未换词的其他段不需要重校"
        )

    slot_no = int(slots["used"]) + 1
    doc: Dict[str, Any] = {
        "schema": SCHEMA_PROOFREAD,
        "record_id": pr_id,
        "sequence": sequence,
        "version": version,
        "message_id": f"MSG-{sequence}-v{version}",
        "source_check_id": src["check_id"],
        "source_check_path": f"supplement/source/{src['check_id']}.source-check.json",
        "source_check_sha256": sha256_hex((d.source_dir / f"{src['check_id']}.source-check.json").read_bytes()),
        "body_sha256": src["body_sha256"],
        "reviewer": reviewer,
        "slot_no": slot_no,
        "proofread_at": now_iso(),
        "scope": "仅校读该场段该版次的观众可见正文与编号；不校读/不采用备注、便签",
        "checks": [
            "场段编号与版本编号齐全且与来源核验单一致",
            "正文摘要与来源证明绑定的正文一致",
            "正文无截断、无备注/便签内容混入、文字可正常阅读",
        ],
        "verdict": "proofread-passed",
    }
    signed = sign_doc(doc, store.key(PROOFREADER_ROLE)["secret_hex"])
    store.write_json(rec_path, signed)

    slots["used"] = slot_no
    slots.setdefault("records", []).append(pr_id)
    slots["updated_at"] = now_iso()
    store.write_json(
        d.slots_path,
        sign_doc({k: v for k, v in slots.items() if k != "signature"}, store.key(SUPPLEMENT_ROLE)["secret_hex"]),
    )
    _append_jsonl(
        d.slot_log,
        {"at": now_iso(), "record_id": pr_id, "sequence": sequence, "version": version, "slot_no": slot_no},
    )
    engine.append_audit(
        store,
        PROOFREADER_ROLE,
        "segment-proofread-passed",
        record_id=pr_id,
        sequence=sequence,
        version=version,
        slot_no=slot_no,
        reviewer=reviewer,
    )
    return signed


def load_proofread(store: Store, sequence: str, version: int) -> Dict[str, Any]:
    d = SupplementDesk(store)
    path = d.proofread_dir / f"PR-{sequence}-v{version}.proofread.json"
    if not path.exists():
        raise SimError(f"场段 {sequence} v{version} 尚无人工校读记录")
    return _read_signed(path, store.public_for(PROOFREADER_ROLE), "校读记录")


# ---------------------------------------------------------------------------
# 拼接公开导览件（只拼当前有据、已校读、有资格的版次）
# ---------------------------------------------------------------------------

def current_live_version(store: Store, sequence: str) -> Optional[int]:
    """联播程序中该场段在当前有效会话里的最高正式版次（送稿元数据为据）。"""
    pointer = store.active_pointer()
    active_sid = pointer["active_session_id"] if pointer and pointer.get("convention_valid") else None
    best: Optional[int] = None
    for p in sorted(store.messages_dir.glob(f"MSG-{sequence}-v*.json")):
        message_id = p.name[: -len(".json")]
        try:
            meta = engine.load_message_meta(store, message_id)
        except SimError:
            continue
        if active_sid is not None and meta.get("session_id") != active_sid:
            continue
        try:
            ver = int(meta["version"])
        except (KeyError, TypeError, ValueError):
            continue
        if best is None or ver > best:
            best = ver
    return best


def readiness_for_segment(store: Store, sequence: str) -> Dict[str, Any]:
    """该场段“当前正式版”是否已具备 来源核验 + 同版校读。

    换词后当前版次尚未齐备时返回不可拼及原因；不会回退去拼已被正式更换的旧版
    （旧版只保留在历史拼接记录中，仍可独立重验）。
    """
    d = SupplementDesk(store)
    cur = current_live_version(store, sequence)
    if cur is None:
        return {
            "current_version": None,
            "component": None,
            "reason": REASON_SOURCE_INSUFFICIENT,
            "detail": "联播程序当前有效会话中没有该场段的送稿记录",
        }
    src_path = d.source_dir / f"SRC-{sequence}-v{cur}.source-check.json"
    if not src_path.exists():
        return {
            "current_version": cur,
            "component": None,
            "reason": REASON_SOURCE_INSUFFICIENT,
            "detail": (
                f"当前正式版 v{cur} 尚无来源岗可播核验：须两席真实显示 v{cur} 并完成同文/转台交接证明；"
                f"若旧席仍停留在上一版，新稿证据不足，便签/备注/未显示修订不能补证"
            ),
        }
    try:
        src = _read_signed(src_path, store.public_for(SOURCE_ROLE), "来源核验单")
    except SimError as exc:
        return {"current_version": cur, "component": None, "reason": REASON_SOURCE_INSUFFICIENT, "detail": str(exc)}
    if src.get("verdict") != "broadcastable":
        return {"current_version": cur, "component": None, "reason": REASON_SOURCE_INSUFFICIENT,
                "detail": f"{src.get('check_id')} 未给出可播结论"}
    pr_path = d.proofread_dir / f"PR-{sequence}-v{cur}.proofread.json"
    if not pr_path.exists():
        return {
            "current_version": cur,
            "component": None,
            "reason": REASON_NOT_PROOFREAD,
            "detail": f"当前正式版 v{cur} 已通过来源核验，但尚未完成同版人工校读（当晚校位有限）",
        }
    try:
        pr = _read_signed(pr_path, store.public_for(PROOFREADER_ROLE), "校读记录")
    except SimError as exc:
        return {"current_version": cur, "component": None, "reason": REASON_NOT_PROOFREAD, "detail": str(exc)}
    if pr.get("body_sha256") != src.get("body_sha256"):
        return {
            "current_version": cur,
            "component": None,
            "reason": REASON_HASH_MISMATCH,
            "detail": f"v{cur} 校读记录与来源核验正文摘要不一致",
        }
    return {
        "current_version": cur,
        "component": (cur, src, pr, src_path, pr_path),
        "reason": None,
        "detail": None,
    }


def render_guide_text(
    *,
    assembly_id: str,
    guide_id: str,
    date: str,
    audience_id: str,
    audience_name: str,
    reservation_id: str,
    components: List[Dict[str, Any]],
    excluded: List[Dict[str, Any]],
    built_at: str,
    flow: str = FLOW_PER_SEGMENT,
) -> str:
    total = len(components) + len(excluded)
    ready_labels = "、".join(f"{c['sequence']}(v{c['version']})" for c in components) or "（无）"
    lines: List[str] = []
    bar = "=" * 72
    thin = "-" * 72
    lines += [
        bar,
        "馆外补听 · 公开文字导览（馆外补听席出具）",
        bar,
        f"导览编号: {guide_id}",
        f"拼接记录: {assembly_id}（流程：{flow}）",
        f"场次: {SCENE}    导览日期: {date}",
        f"观众: {audience_id}（{audience_name}）",
        f"补听预约: {reservation_id}（已售预约，共 {total} 个场段；本件收录 {len(components)} 个）",
        f"本件收录版次: {ready_labels}",
        f"出具时间: {built_at}",
        thin,
        "来源与校读规则：每个场段只采用联播程序实际显示并签名回单、且经本场会话约定",
        "核对的版次；来源岗核验单与人工校读记录逐段、逐版绑定。便签、当班/场记备注、",
        "新席备注渲染、旧席未实际显示的修订，一律不是本导览的来源。",
        bar,
    ]
    for c in components:
        lines += [
            "",
            f"【场段 {c['order']} / 预约共 {total} 段】",
            f"场段编号: {c['sequence']}    版次编号: v{c['version']}    联播消息: {c['message_id']}",
            f"来源证明: {c['proof_path']}（{c['proof_type']}，签名/摘要/会话校验通过）",
            f"来源核验单: {c['source_check_id']}",
            f"人工校读记录: {c['proof_record_id']}（校位 #{c['slot_no']}，校读员 {c['reviewer']}，结论 {c['verdict']}）",
            f"正文 SHA256: {c['body_sha256']}",
            thin,
            c["body"],
            bar,
        ]
    if excluded:
        lines += [
            "",
            thin,
            "【本预约未收录场段 · 真实欠发/资格状态】",
        ]
        for e in excluded:
            lines.append(f"  - 场段 {e['sequence']}: {e['reason']} —— {e['detail']}")
        eligibility_blocked = any(
            e.get("reason") in (REASON_ENTITLEMENT_REVOKED, REASON_NO_ENTITLEMENT) for e in excluded
        )
        lines += [thin]
        if eligibility_blocked:
            lines += [
                "说明：因观众当日资格被撤销/缺失而未收录的场段，不会随任何合稿邮出；",
                "只有补听权恢复且该版来源核验、同版校读齐备后，才会另行拼接并出具送达回执。",
            ]
        else:
            lines += [
                "说明：未到齐的场段不会以任何旁证文本凑入本导览；补齐当前正式版的来源核验",
                "与同版校读后，将另行拼接完整导览并出具新的送达回执。",
            ]
        lines += [bar]
    lines += [
        "",
        "核验方式: bin/supplement-desk reverify --root <根> --assembly " + assembly_id,
        "（重验拼接签名、导览文件摘要、各段来源核验/校读签名与联播证明链）",
        bar,
    ]
    return "\n".join(lines) + "\n"


def assemble_guide(
    store: Store,
    audience_id: str,
    date: Optional[str] = None,
    reservation_id: Optional[str] = None,
    require_complete: bool = False,
) -> Dict[str, Any]:
    d = desk(store)
    aud = load_audience(store, audience_id)
    ledger = load_ledger(store, audience_id)
    rid = reservation_id or ledger["reservation_id"]
    res = load_reservation(store, rid)
    if res["audience_id"] != audience_id:
        raise SimError(f"预约 {rid} 不属于观众 {audience_id}")
    day = date or ledger["date"]
    if res.get("date") != day or ledger.get("date") != day:
        raise SimError(f"导览日期 {day} 与预约/资格台账日期不一致")

    components: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    for order, seq in enumerate(res["segments"], start=1):
        seg_state = ledger.get("segments", {}).get(seq, {})
        state = seg_state.get("state")
        if state == "revoked":
            excluded.append(
                {
                    "order": order,
                    "sequence": seq,
                    "reason": REASON_ENTITLEMENT_REVOKED,
                    "detail": f"观众当日对该段的补听权已撤销（{seg_state.get('reason', '')}）；不得随合稿邮出",
                }
            )
            continue
        if state != "granted":
            excluded.append(
                {
                    "order": order,
                    "sequence": seq,
                    "reason": REASON_NO_ENTITLEMENT,
                    "detail": "资格台账中没有该场段的有效授予",
                }
            )
            continue
        readiness = readiness_for_segment(store, seq)
        comp = readiness["component"]
        if comp is None:
            excluded.append(
                {
                    "order": order,
                    "sequence": seq,
                    "reason": readiness["reason"],
                    "detail": readiness["detail"],
                    "current_version": f"v{readiness['current_version']}" if readiness["current_version"] else None,
                }
            )
            continue
        ver, src, pr, src_path, pr_path = comp
        proof = store.read_json(store.root / src["proof_path"])
        body, body_hash = _authoritative_body(store, proof, src["message_id"])
        if body_hash != src["body_sha256"] or body_hash != pr["body_sha256"]:
            raise SimError(f"{seq} v{ver} 正文摘要在来源/校读环节不一致，拒绝拼接")
        components.append(
            {
                "order": order,
                "sequence": seq,
                "version": ver,
                "message_id": src["message_id"],
                "proof_type": src["proof_type"],
                "proof_path": src["proof_path"],
                "source_check_id": src["check_id"],
                "source_check_path": _rel(store.root, src_path),
                "source_check_sha256": sha256_hex(src_path.read_bytes()),
                "proof_record_id": pr["record_id"],
                "proof_record_path": _rel(store.root, pr_path),
                "proof_record_sha256": sha256_hex(pr_path.read_bytes()),
                "slot_no": pr["slot_no"],
                "reviewer": pr["reviewer"],
                "verdict": pr["verdict"],
                "body_sha256": body_hash,
                "body": body,
            }
        )

    complete = len(components) == len(res["segments"])
    if require_complete and not complete:
        missing = ", ".join(f"{e['sequence']}({e['reason']})" for e in excluded)
        raise SimError(f"ASSEMBLY_INCOMPLETE: 预约 {rid} 尚未全部到场段可拼，拒绝出整单: {missing}")

    existing = [
        p for p in d.assembly_dir.glob(f"ASM-{audience_id}-*.assembly.json")
        if json.loads(p.read_text(encoding="utf-8")).get("audience_id") == audience_id
    ]
    asm_id = f"ASM-{audience_id}-{len(existing) + 1:02d}"
    guide_id = f"GUIDE-{asm_id}"
    built_at = now_iso()
    guide_text = render_guide_text(
        assembly_id=asm_id,
        guide_id=guide_id,
        date=day,
        audience_id=audience_id,
        audience_name=aud["display_name"],
        reservation_id=rid,
        components=components,
        excluded=excluded,
        built_at=built_at,
    )
    guide_path = d.guide_dir / f"{guide_id}.txt"
    store.write_text(guide_path, guide_text)

    asm_doc: Dict[str, Any] = {
        "schema": SCHEMA_ASSEMBLY,
        "assembly_id": asm_id,
        "guide_id": guide_id,
        "flow": FLOW_PER_SEGMENT,
        "scene_id": SCENE,
        "date": day,
        "audience_id": audience_id,
        "audience_name": aud["display_name"],
        "reservation_id": rid,
        "reservation_segments": list(res["segments"]),
        "built_at": built_at,
        "complete": complete,
        "segments": [
            {k: v for k, v in c.items() if k != "body"} for c in components
        ],
        "excluded": excluded,
        "guide_path": _rel(store.root, guide_path),
        "guide_sha256": sha256_hex(guide_text),
        "policy": "只拼当前有已验证来源+同版校读+当日资格的场段；旧拼接记录保持不变可重验",
    }
    signed = sign_doc(asm_doc, store.key(SUPPLEMENT_ROLE)["secret_hex"])
    asm_path = d.assembly_dir / f"{asm_id}.assembly.json"
    store.write_json(asm_path, signed)
    engine.append_audit(
        store,
        SUPPLEMENT_ROLE,
        "guide-assembled",
        assembly_id=asm_id,
        guide_id=guide_id,
        audience_id=audience_id,
        reservation_id=rid,
        complete=complete,
        included=[f"{c['sequence']}-v{c['version']}" for c in components],
        excluded=[f"{e['sequence']}:{e['reason']}" for e in excluded],
        guide_path=asm_doc["guide_path"],
    )
    signed["_assembly_path"] = str(asm_path)
    signed["_guide_path"] = str(guide_path)
    signed["_guide_text"] = guide_text
    return signed


def load_assembly(store: Store, assembly_id_or_path: str) -> Tuple[Dict[str, Any], Path]:
    d = SupplementDesk(store)
    candidate = Path(assembly_id_or_path)
    if candidate.exists():
        path = candidate
    else:
        path = d.assembly_dir / f"{assembly_id_or_path}.assembly.json"
    if not path.is_absolute():
        path = store.root / path
    if not path.exists():
        raise SimError(f"找不到拼接记录: {assembly_id_or_path}")
    doc = _read_signed(path, store.public_for(SUPPLEMENT_ROLE), "拼接记录")
    return doc, path


# ---------------------------------------------------------------------------
# 欠发状态回执
# ---------------------------------------------------------------------------

def build_shortfall(store: Store, asm: Dict[str, Any]) -> Dict[str, Any]:
    d = desk(store)
    sf_id = f"SF-{asm['assembly_id']}"
    sf_path = d.shortfall_dir / f"{sf_id}.shortfall.json"
    if sf_path.exists():
        return _read_signed(sf_path, store.public_for(SUPPLEMENT_ROLE), "欠发回执")
    outstanding = asm.get("excluded", [])
    eligibility_blocked = any(
        e.get("reason") in (REASON_ENTITLEMENT_REVOKED, REASON_NO_ENTITLEMENT) for e in outstanding
    )
    if eligibility_blocked:
        statement = (
            "该已售预约中存在观众当日资格被撤销/缺失的场段；本回执如实列明。"
            "被撤权场段不会随合稿邮出；资格恢复且版次证据/校读齐备后才可纳入新导览。"
        )
    else:
        statement = (
            "该已售预约请求的全部场段尚未到齐；本回执如实列明欠发场段、版次状态与原因。"
            "观众不会收到以旁证文本凑数的场段；待当前正式版完成真实显示核对、来源核验与"
            "同版校读且资格有效后，补听席将拼接完整导览并出具新的送达回执。"
        )
    doc: Dict[str, Any] = {
        "schema": SCHEMA_SHORTFALL,
        "shortfall_id": sf_id,
        "assembly_id": asm["assembly_id"],
        "guide_id": asm["guide_id"],
        "audience_id": asm["audience_id"],
        "audience_name": asm["audience_name"],
        "reservation_id": asm["reservation_id"],
        "date": asm["date"],
        "issued_at": now_iso(),
        "order_complete": bool(asm.get("complete")),
        "outstanding": outstanding,
        "statement": statement,
    }
    signed = sign_doc(doc, store.key(SUPPLEMENT_ROLE)["secret_hex"])
    store.write_json(sf_path, signed)

    lines = [
        "馆外补听 · 欠发状态回执（真实欠发，不凑段）",
        "=" * 72,
        f"欠发回执编号: {sf_id}",
        f"对应拼接: {asm['assembly_id']} / 导览 {asm['guide_id']}",
        f"观众: {asm['audience_id']}（{asm['audience_name']}）",
        f"预约: {asm['reservation_id']}  日期: {asm['date']}",
        f"出具时间: {doc['issued_at']}",
        "-" * 72,
        "尚未兑现的预约场段:",
    ]
    for e in outstanding:
        lines.append(f"  · 场段 {e['sequence']}: {e['reason']}")
        lines.append(f"      {e['detail']}")
    lines += [
        "-" * 72,
        doc["statement"],
        "=" * 72,
    ]
    txt_path = d.shortfall_dir / f"{sf_id}.欠发状态.txt"
    store.write_text(txt_path, "\n".join(lines) + "\n")
    return signed


def shortfall_text_path(store: Store, sf: Dict[str, Any]) -> Path:
    return SupplementDesk(store).shortfall_dir / f"{sf['shortfall_id']}.欠发状态.txt"


# ---------------------------------------------------------------------------
# 送达（补听窗口/远端投递箱）与观众签收回执
# ---------------------------------------------------------------------------

def _validate_assembly_for_delivery(store: Store, asm: Dict[str, Any]) -> None:
    """送达前再核一次：拼接签名、导览文件、各段组件与当前资格仍然成立。"""
    d = SupplementDesk(store)
    guide_path = store.root / asm["guide_path"]
    if not guide_path.exists() or sha256_hex(guide_path.read_text(encoding="utf-8")) != asm["guide_sha256"]:
        raise SimError(f"导览文件缺失或摘要已变，不能送达: {asm['guide_id']}")
    ledger = load_ledger(store, asm["audience_id"])
    for seg in asm["segments"]:
        state = ledger.get("segments", {}).get(seg["sequence"], {}).get("state")
        if state != "granted":
            raise SimError(
                f"{REASON_ENTITLEMENT_REVOKED}: 拼接 {asm['assembly_id']} 中的场段 "
                f"{seg['sequence']} 资格在拼接后发生变化（{state}）；请重新拼接，不能按旧合稿邮出"
            )
        src_path = store.root / seg["source_check_path"]
        pr_path = store.root / seg["proof_record_path"]
        src = _read_signed(src_path, store.public_for(SOURCE_ROLE), "来源核验单")
        pr = _read_signed(pr_path, store.public_for(PROOFREADER_ROLE), "校读记录")
        if sha256_hex(src_path.read_bytes()) != seg["source_check_sha256"]:
            raise SimError(f"来源核验单摘要与拼接记录不符: {seg['source_check_id']}")
        if sha256_hex(pr_path.read_bytes()) != seg["proof_record_sha256"]:
            raise SimError(f"校读记录摘要与拼接记录不符: {seg['proof_record_id']}")
        if src["body_sha256"] != seg["body_sha256"] or pr["body_sha256"] != seg["body_sha256"]:
            raise SimError(f"场段 {seg['sequence']} 正文摘要在送达复核时不一致")
        engine.verify_saved_proof(store, store.root / seg["proof_path"])
    for e in asm.get("excluded", []):
        if e.get("reason") == REASON_ENTITLEMENT_REVOKED:
            # 排除项保持排除即可；若台账状态后来恢复，也不自动把旧拼接升级。
            continue


def deliver_guide(
    store: Store, assembly_id: str, channel: Optional[str] = None
) -> Dict[str, Any]:
    d = desk(store)
    asm, asm_path = load_assembly(store, assembly_id)
    if not verify_doc(asm, store.public_for(SUPPLEMENT_ROLE)):
        raise SimError("拼接记录签名无效")
    _validate_assembly_for_delivery(store, asm)

    aid = asm["audience_id"]
    aud = load_audience(store, aid)
    chan = channel or aud.get("channel", "window")
    del_id = f"DEL-{asm['assembly_id']}"
    ddir = d.delivery_dir(aid)
    delivery_path = ddir / f"{del_id}.delivery.json"
    ack_path = ddir / f"{del_id}.ack.json"
    if delivery_path.exists():
        if ack_path.exists():
            raise SimError(
                f"{REASON_ALREADY_DELIVERED}: {asm['guide_id']} 已实际送达 {aid} 且观众已签收回执；"
                "送达状态可用 supplement-desk status 查询"
            )
        existing = _read_signed(delivery_path, store.public_for(SUPPLEMENT_ROLE), "送达记录")
        existing["_delivery_path"] = str(delivery_path)
        existing["_receipt_text_path"] = str(ddir / f"{del_id}.送达回执.txt")
        existing["_outbox_path"] = str(d.outbox_dir(aid) / f"{asm['guide_id']}.guide.txt")
        return existing

    guide_src = store.root / asm["guide_path"]
    out_dir = d.outbox_dir(aid)
    out_guide = out_dir / f"{asm['guide_id']}.guide.txt"
    shutil.copyfile(guide_src, out_guide)
    out_rel = _rel(store.root, out_guide)

    sf_doc = None
    sf_txt_rel = None
    if not asm.get("complete"):
        sf_doc = build_shortfall(store, asm)
        sf_txt = shortfall_text_path(store, sf_doc)
        out_sf = out_dir / f"{sf_doc['shortfall_id']}.欠发状态回执.txt"
        shutil.copyfile(sf_txt, out_sf)
        sf_txt_rel = _rel(store.root, out_sf)

    delivery: Dict[str, Any] = {
        "schema": SCHEMA_DELIVERY,
        "delivery_id": del_id,
        "assembly_id": asm["assembly_id"],
        "guide_id": asm["guide_id"],
        "audience_id": aid,
        "audience_name": asm["audience_name"],
        "reservation_id": asm["reservation_id"],
        "date": asm["date"],
        "channel": chan,
        "guide_path": asm["guide_path"],
        "outbox_path": out_rel,
        "guide_sha256": asm["guide_sha256"],
        "segment_refs": [
            {
                "sequence": s["sequence"],
                "version": s["version"],
                "message_id": s["message_id"],
                "source_check_id": s["source_check_id"],
                "proof_record_id": s["proof_record_id"],
            }
            for s in asm["segments"]
        ],
        "complete": bool(asm.get("complete")),
        "excluded": asm.get("excluded", []),
        "shortfall_id": sf_doc["shortfall_id"] if sf_doc else None,
        "shortfall_outbox_path": sf_txt_rel,
        "recipient": {
            "audience_id": aid,
            "display_name": asm["audience_name"],
            "delivery_location": out_rel,
            "channel": chan,
            "evidence": "文件写入该观众专属投递/窗口目录取证；观众签收回执另由 audience 钥匙签名",
        },
        "delivered_at": now_iso(),
        "status": "delivered-to-recipient-folder",
    }
    signed = sign_doc(delivery, store.key(SUPPLEMENT_ROLE)["secret_hex"])
    store.write_json(delivery_path, signed)

    # 随送达记录出具一份人读送达回执（含签名值，可供外部核对）。
    receipt_txt = ddir / f"{del_id}.送达回执.txt"
    receipt_lines = [
        "馆外补听席 · 导览送达回执",
        "=" * 72,
        f"送达回执编号: {del_id}",
        f"导览编号: {asm['guide_id']}（拼接记录 {asm['assembly_id']}）",
        f"收件观众: {aid}（{asm['audience_name']}）  通道: {chan}",
        f"预约: {asm['reservation_id']}  日期: {asm['date']}",
        f"送达文件: {out_rel}",
        f"导览 SHA256: {asm['guide_sha256']}",
        "场段/版本:",
    ]
    for ref in delivery["segment_refs"]:
        receipt_lines.append(
            f"  - {ref['sequence']} v{ref['version']} ({ref['message_id']}) "
            f"来源 {ref['source_check_id']} / 校读 {ref['proof_record_id']}"
        )
    if delivery["shortfall_id"]:
        receipt_lines.append(f"欠发状态回执: {delivery['shortfall_id']}（{sf_txt_rel}）")
    receipt_lines += [
        f"送达时间: {delivery['delivered_at']}",
        f"补听席签名: {signed['signature']}",
        "权威回执 JSON: " + _rel(store.root, delivery_path),
        "=" * 72,
    ]
    store.write_text(receipt_txt, "\n".join(receipt_lines) + "\n")

    engine.append_audit(
        store,
        SUPPLEMENT_ROLE,
        "guide-delivered",
        delivery_id=del_id,
        guide_id=asm["guide_id"],
        audience_id=aid,
        channel=chan,
        outbox_path=out_rel,
        complete=delivery["complete"],
        shortfall_id=delivery["shortfall_id"],
    )
    signed["_delivery_path"] = str(delivery_path)
    signed["_receipt_text_path"] = str(receipt_txt)
    signed["_outbox_path"] = str(out_guide)
    return signed


def acknowledge_delivery(store: Store, delivery_id: str) -> Dict[str, Any]:
    d = desk(store)
    matches = list(d.delivery_root.glob(f"*/{delivery_id}.delivery.json"))
    if not matches:
        # 也允许传完整路径或 DEL 号缺省前缀。
        matches = list(d.delivery_root.rglob(f"{delivery_id}.delivery.json"))
    if not matches:
        raise SimError(f"找不到送达记录: {delivery_id}")
    delivery_path = matches[0]
    delivery = _read_signed(delivery_path, store.public_for(SUPPLEMENT_ROLE), "送达记录")
    aid = delivery["audience_id"]
    ack_path = d.delivery_dir(aid) / f"{delivery_id}.ack.json"
    if ack_path.exists():
        existing_ack = _read_signed(ack_path, _audience_pub(store, aid), "观众签收回执")
        existing_ack["_ack_path"] = str(ack_path)
        return existing_ack

    out_guide = store.root / delivery["outbox_path"]
    if not out_guide.exists():
        raise SimError(f"观众投递箱中的导览文件缺失: {delivery['outbox_path']}")
    if sha256_hex(out_guide.read_text(encoding="utf-8")) != delivery["guide_sha256"]:
        raise SimError("观众签收时导览文件摘要与送达记录不符")

    _, pub_hex = _audience_key(store, aid)
    ack: Dict[str, Any] = {
        "schema": SCHEMA_ACK,
        "ack_id": f"ACK-{delivery_id}",
        "delivery_id": delivery_id,
        "assembly_id": delivery["assembly_id"],
        "guide_id": delivery["guide_id"],
        "audience_id": aid,
        "guide_sha256": delivery["guide_sha256"],
        "received_path": delivery["outbox_path"],
        "received_at": now_iso(),
        "statement": "已收到该版公开文字导览文件，可正常打开；场段编号与版本编号与回执一致",
        "segment_refs": delivery["segment_refs"],
    }
    secret, _ = _audience_key(store, aid)
    signed = sign_doc(ack, secret)
    store.write_json(ack_path, signed)
    engine.append_audit(
        store,
        SUPPLEMENT_ROLE,
        "delivery-acknowledged",
        delivery_id=delivery_id,
        audience_id=aid,
        guide_id=delivery["guide_id"],
        ack_path=_rel(store.root, ack_path),
    )
    signed["_ack_path"] = str(ack_path)
    return signed


def _audience_pub(store: Store, audience_id: str) -> str:
    d = SupplementDesk(store)
    kp = d.audience_key_dir / f"{audience_id}.key.json"
    if kp.exists():
        return store.read_json(kp)["public_hex"]
    ring = store.read_json(d.audience_keyring)
    return ring["audiences"][audience_id]


# ---------------------------------------------------------------------------
# 状态总览：谁有资格、哪版已核/已校、导览哪版已送达、整单何时兑现
# ---------------------------------------------------------------------------

def _all_reservations(store: Store) -> List[Dict[str, Any]]:
    d = SupplementDesk(store)
    out: List[Dict[str, Any]] = []
    for p in sorted(d.reservation_dir.glob("*.reservation.json")):
        out.append(_read_signed(p, store.public_for(SUPPLEMENT_ROLE), "补听预约"))
    return out


def order_status(store: Store, reservation_id: Optional[str] = None, audience_id: Optional[str] = None) -> Dict[str, Any]:
    desk(store)
    reservations = _all_reservations(store)
    if reservation_id:
        reservations = [r for r in reservations if r["reservation_id"] == reservation_id]
        if not reservations:
            raise SimError(f"找不到预约: {reservation_id}")
    if audience_id:
        reservations = [r for r in reservations if r["audience_id"] == audience_id]
        if not reservations:
            raise SimError(f"观众 {audience_id} 没有已登记预约")

    reports: List[Dict[str, Any]] = []
    for res in reservations:
        aid = res["audience_id"]
        ledger = load_ledger(store, aid)
        d = SupplementDesk(store)

        delivery_rows: List[Dict[str, Any]] = []
        delivery_docs: List[Dict[str, Any]] = []
        for dp in sorted(d.delivery_dir(aid).glob("DEL-*.delivery.json")):
            dlv = _read_signed(dp, store.public_for(SUPPLEMENT_ROLE), "送达记录")
            delivery_docs.append(dlv)
            ack_path = dp.with_name(dp.name.replace(".delivery.json", ".ack.json"))
            ack = None
            if ack_path.exists():
                ack = _read_signed(ack_path, _audience_pub(store, aid), "观众签收回执")
            delivery_rows.append(
                {
                    "delivery_id": dlv["delivery_id"],
                    "assembly_id": dlv["assembly_id"],
                    "guide_id": dlv["guide_id"],
                    "complete": dlv["complete"],
                    "channel": dlv.get("channel"),
                    "delivered_at": dlv["delivered_at"],
                    "status": dlv["status"],
                    "acknowledged": ack is not None,
                    "acked_at": ack["received_at"] if ack else None,
                    "shortfall_id": dlv.get("shortfall_id"),
                    "segment_refs": [
                        {"sequence": r["sequence"], "version": r["version"]}
                        for r in dlv["segment_refs"]
                    ],
                    "outbox_path": dlv["outbox_path"],
                }
            )

        segment_rows: List[Dict[str, Any]] = []
        for seq in res["segments"]:
            ent = ledger.get("segments", {}).get(seq, {})
            readiness = readiness_for_segment(store, seq)
            comp = readiness["component"]
            delivered_versions = sorted(
                {f"v{r['version']}" for dlv in delivery_docs for r in dlv["segment_refs"] if r["sequence"] == seq}
            )
            acknowledged_versions = sorted(
                {
                    f"v{r['version']}"
                    for row in delivery_rows
                    if row["acknowledged"]
                    for r in row["segment_refs"]
                    if r["sequence"] == seq
                }
            )
            row: Dict[str, Any] = {
                "sequence": seq,
                "entitlement": ent.get("state", "none"),
                "entitlement_reason": ent.get("reason"),
                "live_version": f"v{readiness['current_version']}" if readiness["current_version"] else None,
                "current_ready_version": f"v{comp[0]}" if comp else None,
                "source_check": comp[1]["check_id"] if comp else None,
                "proof_record": comp[2]["record_id"] if comp else None,
                "slot_no": comp[2].get("slot_no") if comp else None,
                "delivered_versions": delivered_versions,
                "acknowledged_versions": acknowledged_versions,
            }
            if comp is None:
                row["readiness_reason"] = readiness["reason"]
                row["readiness_detail"] = readiness["detail"]
            segment_rows.append(row)

        # 整单兑现：存在一份“完整拼接 + 观众已签收”的送达。
        fulfilled_delivery = next(
            (
                x for x in delivery_rows
                if x["complete"] and x["acknowledged"]
            ),
            None,
        )
        outstanding = [
            {
                "sequence": row["sequence"],
                "reason": row.get("readiness_reason") or (
                    REASON_ENTITLEMENT_REVOKED if row["entitlement"] == "revoked" else "NOT_DELIVERED"
                ),
                "entitlement": row["entitlement"],
                "current_ready_version": row["current_ready_version"],
                "acknowledged_versions": row["acknowledged_versions"],
            }
            for row in segment_rows
            if not (
                row["current_ready_version"]
                and row["current_ready_version"] in row["acknowledged_versions"]
                and row["entitlement"] == "granted"
            )
        ]
        reports.append(
            {
                "reservation_id": res["reservation_id"],
                "audience_id": aid,
                "audience_name": res.get("display_name"),
                "date": res["date"],
                "channel": res.get("channel"),
                "segments": segment_rows,
                "deliveries": delivery_rows,
                "fulfilled": fulfilled_delivery is not None,
                "fulfilled_at": fulfilled_delivery["acked_at"] if fulfilled_delivery else None,
                "fulfillment_delivery_id": fulfilled_delivery["delivery_id"] if fulfilled_delivery else None,
                "fulfillment_guide_id": fulfilled_delivery["guide_id"] if fulfilled_delivery else None,
                "outstanding": outstanding,
            }
        )
    if reservation_id or audience_id:
        return reports[0]
    return {"schema": "supplement/desk-status/v1", "generated_at": now_iso(), "reservations": reports}


# ---------------------------------------------------------------------------
# 旧拼接记录重验
# ---------------------------------------------------------------------------

def reverify_assembly(store: Store, assembly_id_or_path: str) -> Dict[str, Any]:
    d = desk(store)
    asm, asm_path = load_assembly(store, assembly_id_or_path)
    checks: List[Dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        if not ok:
            raise SimError(f"拼接重验失败 [{name}] {detail}")
        checks.append({"name": name, "ok": True, "detail": detail})

    check("assembly-signature", verify_doc(asm, store.public_for(SUPPLEMENT_ROLE)), asm_path.name)
    guide_path = store.root / asm["guide_path"]
    check("guide-file-exists", guide_path.exists(), asm["guide_path"])
    guide_text = guide_path.read_text(encoding="utf-8")
    check("guide-sha256", sha256_hex(guide_text) == asm["guide_sha256"], asm["guide_id"])

    # 用各组件当前仍可验证的来源正文，按记录时的时间戳重新渲染，必须逐字一致。
    rebuilt_components: List[Dict[str, Any]] = []
    for seg in asm["segments"]:
        src_path = store.root / seg["source_check_path"]
        pr_path = store.root / seg["proof_record_path"]
        check(f"source-check-signature:{seg['sequence']}-v{seg['version']}",
              verify_doc(_read_signed(src_path, store.public_for(SOURCE_ROLE), "来源核验单"),
                        store.public_for(SOURCE_ROLE)), seg["source_check_id"])
        check(f"source-check-hash:{seg['sequence']}", sha256_hex(src_path.read_bytes()) == seg["source_check_sha256"])
        check(f"proofread-signature:{seg['sequence']}-v{seg['version']}",
              verify_doc(_read_signed(pr_path, store.public_for(PROOFREADER_ROLE), "校读记录"),
                        store.public_for(PROOFREADER_ROLE)), seg["proof_record_id"])
        check(f"proofread-hash:{seg['sequence']}", sha256_hex(pr_path.read_bytes()) == seg["proof_record_sha256"])
        proof_result = engine.verify_saved_proof(store, store.root / seg["proof_path"])
        check(f"broadcast-proof-chain:{seg['sequence']}-v{seg['version']}", proof_result["valid"], seg["proof_path"])
        proof = store.read_json(store.root / seg["proof_path"])
        body, body_hash = _authoritative_body(store, proof, seg["message_id"])
        check(f"body-hash:{seg['sequence']}", body_hash == seg["body_sha256"])
        rebuilt_components.append(
            {
                "order": len(rebuilt_components) + 1,
                "sequence": seg["sequence"],
                "version": seg["version"],
                "message_id": seg["message_id"],
                "proof_type": seg["proof_type"],
                "proof_path": seg["proof_path"],
                "source_check_id": seg["source_check_id"],
                "proof_record_id": seg["proof_record_id"],
                "slot_no": seg["slot_no"],
                "reviewer": seg["reviewer"],
                "verdict": seg["verdict"],
                "body_sha256": body_hash,
                "body": body,
            }
        )
    # excluded 项仅校验原因码合法。
    for e in asm.get("excluded", []):
        check(f"excluded-reason:{e['sequence']}", isinstance(e.get("reason"), str) and e["reason"])

    rebuilt_text = render_guide_text(
        assembly_id=asm["assembly_id"],
        guide_id=asm["guide_id"],
        date=asm["date"],
        audience_id=asm["audience_id"],
        audience_name=asm["audience_name"],
        reservation_id=asm["reservation_id"],
        components=rebuilt_components,
        excluded=asm.get("excluded", []),
        built_at=asm["built_at"],
        flow=asm.get("flow", FLOW_PER_SEGMENT),
    )
    check("guide-rerender-byte-identical", sha256_hex(rebuilt_text) == asm["guide_sha256"],
          "按历史组件重渲染与原导览逐字一致")
    return {
        "valid": True,
        "assembly_id": asm["assembly_id"],
        "guide_id": asm["guide_id"],
        "assembly_path": str(asm_path),
        "checks": checks,
        "conclusion": (
            "旧拼接记录仍可重验：拼接签名、导览文件、逐段来源核验/校读签名与联播证明链"
            "全部有效；历史版次不被后续换词覆盖。"
        ),
    }


def verify_guide_file(store: Store, guide_path: str) -> Dict[str, Any]:
    p = Path(guide_path)
    if not p.is_absolute():
        p = store.root / p
    if not p.exists():
        raise SimError(f"导览文件不存在: {guide_path}")
    target_hash = sha256_hex(p.read_text(encoding="utf-8"))
    d = SupplementDesk(store)
    for ap in d.assembly_dir.glob("ASM-*.assembly.json"):
        asm = _read_signed(ap, store.public_for(SUPPLEMENT_ROLE), "拼接记录")
        if asm.get("guide_sha256") == target_hash or (store.root / asm["guide_path"]).resolve() == p.resolve():
            return reverify_assembly(store, asm["assembly_id"])
    raise SimError(f"没有任何签名拼接记录对应导览文件: {guide_path}")
