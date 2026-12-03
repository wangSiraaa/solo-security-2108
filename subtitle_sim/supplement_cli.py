"""Command line interface for the 馆外补听席 (off-venue supplement listening desk)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import supplement as sup
from .common import SimError, Store


def default_root() -> str:
    return os.environ.get("SUPPLEMENT_ROOT", os.environ.get("SIM_ROOT", "runtime/supplement"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="supplement-desk",
        description="馆外补听席：公开文字导览的资格/来源/校读/拼接/送达/回执",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=argparse.SUPPRESS, help="联播模拟根目录（与 simulcast-access 同一 --root）")
    common.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")

    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("desk-init", parents=[common], help="建立 supplement/ 状态区与补听席/来源岗/校读席钥匙")
    p.set_defaults(func=cmd_desk_init)

    p = sub.add_parser("designate", parents=[common], help="场记指定补听素材场段")
    p.add_argument("--date", required=True, help="演出/导览日期 YYYY-MM-DD")
    p.add_argument("--segments", required=True, help="逗号分隔场段编号，例如 SUB-101,SUB-102")
    p.add_argument("--designation-id", default=None)
    p.set_defaults(func=cmd_designate)

    p = sub.add_parser("register", parents=[common], help="登记已售补听预约（一份预约可含多个场段）")
    p.add_argument("--audience", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--segments", required=True, help="逗号分隔场段编号")
    p.add_argument("--reservation-id", default=None)
    p.add_argument("--channel", choices=["remote", "window"], default="remote")
    p.set_defaults(func=cmd_register)

    p = sub.add_parser("revoke", parents=[common], help="只撤销某观众对单个场段的当日补听权")
    p.add_argument("--audience", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--segment", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_revoke)

    p = sub.add_parser("grant", parents=[common], help="恢复/授予某观众对单个场段的补听权")
    p.add_argument("--audience", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--segment", required=True)
    p.add_argument("--reason", default="补听资格恢复")
    p.set_defaults(func=cmd_grant)

    p = sub.add_parser("source-check", parents=[common], help="来源岗依据真实回单与本场证明核验场段版次")
    p.add_argument("--segment", required=True)
    p.add_argument("--version", type=int, required=True)
    p.add_argument("--date", default=None)
    p.set_defaults(func=cmd_source_check)

    p = sub.add_parser("slots", parents=[common], help="登记/查看当晚有限的单段人工校位容量")
    p.add_argument("--capacity", type=int, default=None, help="设置校位容量；不给则只查看")
    p.set_defaults(func=cmd_slots)

    p = sub.add_parser("proofread", parents=[common], help="对单个场段的单个版次做人工校读（占用一个校位）")
    p.add_argument("--segment", required=True)
    p.add_argument("--version", type=int, required=True)
    p.add_argument("--reviewer", default=sup.DEFAULT_REVIEWER)
    p.set_defaults(func=cmd_proofread)

    p = sub.add_parser("assemble", parents=[common], help="按当前有据/已校读/有资格版次拼接公开导览")
    p.add_argument("--audience", required=True)
    p.add_argument("--date", default=None)
    p.add_argument("--reservation", default=None)
    p.add_argument("--require-complete", action="store_true", help="预约场段未齐时直接拒绝出件")
    p.set_defaults(func=cmd_assemble)

    p = sub.add_parser("deliver", parents=[common], help="把拼接导览写入观众投递/窗口目录并出送达记录")
    p.add_argument("--assembly", required=True)
    p.add_argument("--channel", choices=["remote", "window"], default=None)
    p.set_defaults(func=cmd_deliver)

    p = sub.add_parser("ack", parents=[common], help="观众对送达记录出具签名收回执")
    p.add_argument("--delivery", required=True)
    p.set_defaults(func=cmd_ack)

    p = sub.add_parser("status", parents=[common], help="查看资格/来源/校读/送达/整单兑现状态")
    p.add_argument("--reservation", default=None)
    p.add_argument("--audience", default=None)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("reverify", parents=[common], help="重验历史拼接记录及其证明链")
    p.add_argument("--assembly", required=True)
    p.set_defaults(func=cmd_reverify)

    p = sub.add_parser("verify-guide", parents=[common], help="按导览文件反查并重重验签名拼接")
    p.add_argument("guide")
    p.set_defaults(func=cmd_verify_guide)

    return parser


def _store(args: argparse.Namespace) -> Store:
    root = getattr(args, "root", None) or default_root()
    return Store(root)


def _emit(args: argparse.Namespace, summary: Dict[str, Any], lines: List[str]) -> None:
    if getattr(args, "format", "text") == "json":
        print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print("\n".join(lines))


def _segs(text: str) -> List[str]:
    return [s.strip() for s in text.split(",") if s.strip()]


def cmd_desk_init(args: argparse.Namespace) -> int:
    store = _store(args)
    d = sup.SupplementDesk(store).ensure()
    summary = {"root": str(store.root), "supplement_dir": str(d.root), "roles": ["supplement", "source", "proofreader"]}
    _emit(
        args,
        summary,
        [
            f"补听席状态区已建立: {d.root}",
            "独立签名角色钥匙: supplement(补听席) / source(来源岗) / proofreader(校读席)",
            "目录: plan/designations registry entitlements source proofread assemblies guides deliveries outbox shortfalls",
        ],
    )
    return 0


def cmd_designate(args: argparse.Namespace) -> int:
    store = _store(args)
    doc = sup.designate_segments(store, args.date, _segs(args.segments), args.designation_id)
    summary = {
        "designation_id": doc["designation_id"],
        "date": doc["date"],
        "segments": [s["sequence"] for s in doc["segments"]],
        "path": f"supplement/plan/designations/{doc['designation_id']}.designation.json",
    }
    _emit(
        args,
        summary,
        [
            f"场记指定单已签署: {doc['designation_id']}（日期 {args.date}）",
            "补听素材场段: " + ", ".join(summary["segments"]),
            "注意: 指定只定场段；版次须由来源岗凭真实回单/本场证明核验。",
        ],
    )
    return 0


def cmd_register(args: argparse.Namespace) -> int:
    store = _store(args)
    out = sup.register_audience(
        store,
        audience_id=args.audience,
        display_name=args.name,
        date=args.date,
        segments=_segs(args.segments),
        reservation_id=args.reservation_id,
        channel=args.channel,
    )
    r = out["reservation"]
    summary = {
        "audience_id": args.audience,
        "display_name": args.name,
        "reservation_id": r["reservation_id"],
        "date": args.date,
        "channel": args.channel,
        "segments": r["segments"],
        "ledger_path": out["ledger_path"],
    }
    _emit(
        args,
        summary,
        [
            f"观众已登记并生成当日资格台账: {args.audience}（{args.name}）",
            f"已售补听预约: {r['reservation_id']}，含 {len(r['segments'])} 个场段: {', '.join(r['segments'])}",
            f"资格台账: {out['ledger_path']}",
        ],
    )
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    store = _store(args)
    ledger = sup.revoke_entitlement(store, args.audience, args.date, args.segment, args.reason)
    state = ledger["segments"][args.segment]
    summary = {
        "audience_id": args.audience,
        "date": args.date,
        "segment": args.segment,
        "state": state["state"],
        "reason": state["reason"],
    }
    _emit(
        args,
        summary,
        [
            f"已只撤销 {args.audience} 对场段 {args.segment} 的当日补听权",
            f"原因: {args.reason}",
            "该段之后不会进入任何拼接/合稿；其余场段资格不变。",
        ],
    )
    return 0


def cmd_grant(args: argparse.Namespace) -> int:
    store = _store(args)
    ledger = sup.grant_entitlement(store, args.audience, args.date, args.segment, args.reason)
    summary = {
        "audience_id": args.audience,
        "segment": args.segment,
        "state": ledger["segments"][args.segment]["state"],
    }
    _emit(args, summary, [f"已恢复 {args.audience} 对场段 {args.segment} 的补听权"])
    return 0


def cmd_source_check(args: argparse.Namespace) -> int:
    store = _store(args)
    doc = sup.source_check_segment(store, args.segment, args.version, args.date)
    summary = {
        "check_id": doc["check_id"],
        "verdict": doc["verdict"],
        "sequence": args.segment,
        "version": args.version,
        "message_id": doc["message_id"],
        "proof_path": doc["proof_path"],
        "body_sha256": doc["body_sha256"],
        "receipts": {k: v["receipt_file"] for k, v in doc["receipts"].items()},
        "excluded_sources": doc["excluded_sources"],
    }
    _emit(
        args,
        summary,
        [
            f"来源岗核验通过: {doc['check_id']} → 可播",
            f"  证明: {doc['proof_path']}（{doc['proof_type']}，{len(doc['proof_verification_checks'])} 项校验）",
            f"  正文 SHA256: {doc['body_sha256']}",
            "  实际回单: " + "; ".join(f"{k}={v['receipt_file']}" for k, v in doc["receipts"].items()),
            "  未采用旁证: 便签 / duty 备注 / 新席备注 / 旧席未显示修订",
        ],
    )
    return 0


def cmd_slots(args: argparse.Namespace) -> int:
    store = _store(args)
    if args.capacity is not None:
        slots = sup.set_slot_capacity(store, args.capacity)
    else:
        slots = sup.load_slots(store)
    summary = {"capacity": slots["capacity"], "used": slots["used"], "remaining": slots["capacity"] - slots["used"], "records": slots.get("records", [])}
    _emit(
        args,
        summary,
        [
            f"当晚单段人工校位: 容量 {summary['capacity']} / 已用 {summary['used']} / 剩余 {summary['remaining']}",
            "已占用: " + (", ".join(summary["records"]) if summary["records"] else "（无）"),
        ],
    )
    return 0


def cmd_proofread(args: argparse.Namespace) -> int:
    store = _store(args)
    doc = sup.proofread_segment(store, args.segment, args.version, args.reviewer)
    summary = {
        "record_id": doc["record_id"],
        "sequence": args.segment,
        "version": args.version,
        "slot_no": doc["slot_no"],
        "reviewer": doc["reviewer"],
        "verdict": doc["verdict"],
        "body_sha256": doc["body_sha256"],
    }
    _emit(
        args,
        summary,
        [
            f"人工校读通过: {doc['record_id']}（占用校位 #{doc['slot_no']}，校读员 {doc['reviewer']}）",
            f"  绑定来源核验: {doc['source_check_id']}；正文 SHA256: {doc['body_sha256']}",
            f"  记录: supplement/proofread/records/{doc['record_id']}.proofread.json",
        ],
    )
    return 0


def cmd_assemble(args: argparse.Namespace) -> int:
    store = _store(args)
    asm = sup.assemble_guide(
        store,
        audience_id=args.audience,
        date=args.date,
        reservation_id=args.reservation,
        require_complete=args.require_complete,
    )
    segment_refs = [
        {
            "sequence": s["sequence"],
            "version": s["version"],
            "message_id": s["message_id"],
            "source_check_id": s["source_check_id"],
            "proof_record_id": s["proof_record_id"],
        }
        for s in asm["segments"]
    ]
    segment_labels = [f"{s['sequence']}-v{s['version']}" for s in asm["segments"]]
    summary = {
        "assembly_id": asm["assembly_id"],
        "guide_id": asm["guide_id"],
        "complete": asm["complete"],
        "audience_id": asm["audience_id"],
        "reservation_id": asm["reservation_id"],
        "segments": segment_refs,
        "segment_labels": segment_labels,
        "excluded": [
            {
                "order": e.get("order"),
                "sequence": e["sequence"],
                "reason": e["reason"],
                "detail": e.get("detail"),
                "current_version": e.get("current_version"),
            }
            for e in asm["excluded"]
        ],
        "guide_path": asm["guide_path"],
        "assembly_path": f"supplement/assemblies/{asm['assembly_id']}.assembly.json",
        "guide_sha256": asm["guide_sha256"],
    }
    lines = [
        f"拼接完成: {asm['assembly_id']} / 导览 {asm['guide_id']}（complete={asm['complete']}）",
        "收录场段版次: " + (", ".join(segment_labels) or "（无）"),
    ]
    for e in asm["excluded"]:
        lines.append(f"  排除 {e['sequence']}: {e['reason']} —— {e['detail']}")
    lines += [
        f"公开导览件: {asm['_guide_path']}",
        f"拼接记录: {asm['_assembly_path']}",
        "下一步: supplement-desk deliver --assembly " + asm["assembly_id"],
    ]
    _emit(args, summary, lines)
    return 0


def cmd_deliver(args: argparse.Namespace) -> int:
    store = _store(args)
    dlv = sup.deliver_guide(store, args.assembly, args.channel)
    summary = {
        "delivery_id": dlv["delivery_id"],
        "assembly_id": dlv["assembly_id"],
        "guide_id": dlv["guide_id"],
        "audience_id": dlv["audience_id"],
        "channel": dlv["channel"],
        "complete": dlv["complete"],
        "outbox_path": dlv["outbox_path"],
        "delivery_path": dlv["_delivery_path"],
        "receipt_text_path": dlv["_receipt_text_path"],
        "shortfall_id": dlv.get("shortfall_id"),
        "delivered_at": dlv["delivered_at"],
    }
    lines = [
        f"导览已送达: {dlv['delivery_id']} → 观众 {dlv['audience_id']}（{dlv['audience_name']} / {dlv['channel']}）",
        f"  可打开正文文件: {dlv['_outbox_path']}",
        f"  送达记录(签名回执 JSON): {dlv['_delivery_path']}",
        f"  人读送达回执: {dlv['_receipt_text_path']}",
    ]
    if dlv.get("shortfall_id"):
        lines.append(f"  同时出具真实欠发状态回执: {dlv['shortfall_id']}（{dlv.get('shortfall_outbox_path')}）")
    lines.append("观众签收: supplement-desk ack --delivery " + dlv["delivery_id"])
    _emit(args, summary, lines)
    return 0


def cmd_ack(args: argparse.Namespace) -> int:
    store = _store(args)
    ack = sup.acknowledge_delivery(store, args.delivery)
    summary = {
        "ack_id": ack["ack_id"],
        "delivery_id": ack["delivery_id"],
        "audience_id": ack["audience_id"],
        "guide_id": ack["guide_id"],
        "guide_sha256": ack["guide_sha256"],
        "acked_at": ack["received_at"],
        "ack_path": ack["_ack_path"],
    }
    _emit(
        args,
        summary,
        [
            f"观众 {ack['audience_id']} 已签名收回执: {ack['ack_id']}",
            f"  对应送达 {ack['delivery_id']} / 导览 {ack['guide_id']}",
            f"  回执文件: {ack['_ack_path']}",
        ],
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    store = _store(args)
    report = sup.order_status(store, reservation_id=args.reservation, audience_id=args.audience)
    if isinstance(report, dict) and "reservations" in report:
        lines = ["补听席当日状态总览:"]
        for r in report["reservations"]:
            lines.extend(_status_lines(r))
    else:
        lines = _status_lines(report)
    _emit(args, report, lines)
    return 0


def _status_lines(r: Dict[str, Any]) -> List[str]:
    lines = [
        "-" * 72,
        f"预约 {r['reservation_id']} | 观众 {r['audience_id']}（{r.get('audience_name')}）"
        f" | {r['date']} | 通道 {r.get('channel')}",
        f"整单兑现: {'是 @ ' + str(r['fulfilled_at']) + '（' + str(r['fulfillment_delivery_id']) + '）' if r['fulfilled'] else '否（尚有欠发/未签收）'}",
    ]
    for s in r["segments"]:
        lines.append(
            f"  场段 {s['sequence']}: 资格={s['entitlement']} "
            f"当前可拼版={s['current_ready_version'] or '无'} "
            f"来源={s['source_check'] or '-'} 校读={s['proof_record'] or '-'} "
            f"已送达={s['delivered_versions'] or []} 已签收={s['acknowledged_versions'] or []}"
        )
        if s.get("readiness_reason"):
            lines.append(f"      未就绪原因: {s['readiness_reason']} —— {s['readiness_detail']}")
    for dlv in r["deliveries"]:
        lines.append(
            f"  送达 {dlv['delivery_id']} [{dlv['guide_id']}] complete={dlv['complete']} "
            f"at={dlv['delivered_at']} 签收={dlv['acknowledged']}"
            + (f" @ {dlv['acked_at']}" if dlv["acked_at"] else "")
            + (f" 欠发={dlv['shortfall_id']}" if dlv.get("shortfall_id") else "")
        )
    if r.get("outstanding"):
        lines.append("  未兑现明细: " + "; ".join(f"{o['sequence']}={o['reason']}" for o in r["outstanding"]))
    return lines


def cmd_reverify(args: argparse.Namespace) -> int:
    store = _store(args)
    result = sup.reverify_assembly(store, args.assembly)
    summary = {
        "valid": result["valid"],
        "assembly_id": result["assembly_id"],
        "guide_id": result["guide_id"],
        "check_count": len(result["checks"]),
        "checks": [c["name"] for c in result["checks"]],
        "conclusion": result["conclusion"],
    }
    lines = [f"PASS {c['name']} {c.get('detail', '')}".rstrip() for c in result["checks"]]
    lines += ["ASSEMBLY_VALID", result["conclusion"]]
    _emit(args, summary, lines)
    return 0


def cmd_verify_guide(args: argparse.Namespace) -> int:
    store = _store(args)
    result = sup.verify_guide_file(store, args.guide)
    summary = {"valid": True, "assembly_id": result["assembly_id"], "guide_id": result["guide_id"], "check_count": len(result["checks"])}
    lines = [f"PASS {c['name']} {c.get('detail', '')}".rstrip() for c in result["checks"]]
    lines += ["GUIDE_VERIFY_VALID", result["conclusion"]]
    _emit(args, summary, lines)
    return 0


def supplement_main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except SimError as exc:
        print(f"拒绝: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"缺少文件: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI should report cleanly
        print(f"内部错误: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(supplement_main())
