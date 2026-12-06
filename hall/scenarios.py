"""The required sessions (场次), executable both as a demo and as tests.

Each ``scene_*`` function builds a fresh synthetic station, performs the
session, asserts the required outcome, and returns a :class:`SceneReport`
with human-readable Chinese transcript lines plus machine-checkable facts.

Scenes
------
1. :func:`scene_duplicate_choice`
   Two visitors choose the same pseudonym concurrently; exactly one claim
   wins and the window still serves the next conflict-free holder.
2. :func:`scene_source_withdrawn_quota_kept`
   The queue quota (two acceptance numbers) stays; a published word's source
   becomes non-public; the stale holder is re-contacted and re-chooses.
3. :func:`scene_contributor_removal`
   Hall-layer reprise of ``baseline_checks/shared.py``: removing one
   contributor leaves the shared transition at the remaining count.
4. :func:`scene_holder_left_candidate_kept`
   The candidate word stays public, but the called holder leaves; the call
   is tracked as no-show, the name is freed and reused, the queue advances.
5. :func:`scene_shift_change_one_room`
   The delivered shift-change scheme: one room, two waiting numbers,
   capacity-gated calls, signed tickets, and rejected wrong-person attempts.
6. :func:`scene_call_grace_policy`
   Original ticket redeemable inside the grace window; after expiry the
   number must be re-contacted before a fresh call.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List

from synth_ime import seal

from . import seed
from .catalog import WordCatalog
from .desk import (
    CALL_ADMITTED,
    CALL_NO_SHOW,
    FakeClock,
    NumberDesk,
    SystemClock,
)
from .tickets import issue_ticket


@dataclass
class SceneReport:
    key: str
    title: str
    lines: List[str] = field(default_factory=list)
    facts: Dict[str, Any] = field(default_factory=dict)


def _station(grace: float = 300.0, clock=None):
    cat = seed.build_catalog(clock=clock)
    ticket_key = seal.new_key()
    desk = NumberDesk(
        cat.key,
        ticket_key=ticket_key,
        shift_id=cat.shift_id,
        ticket_grace=grace,
        clock=clock or SystemClock(),
    )
    desk.ingest_catalog(cat.latest)
    return cat, desk, ticket_key


# ---------------------------------------------------------------- scene 1
def scene_duplicate_choice() -> SceneReport:
    r = SceneReport("duplicate-choice", "场次一：两人同时选同一个化名")
    say = r.lines.append
    cat, desk, _tk = _station()
    desk.open_room(seed.ROOM, capacity=1)
    desk.register("P1", user_id="p1")
    desk.register("P2", user_id="p2")
    say("词库榜单 rev%d：%s" % (cat.latest["revision"], " ".join(cat.public_words())))
    say("受理队列：P1、P2 已持受理号等待；两人在平板上同时点选化名 luno")

    barrier = threading.Barrier(2)
    results: Dict[str, Any] = {}

    def choose(no: str) -> None:
        barrier.wait()
        results[no] = desk.choose_pseudonym(no, "luno")

    t1 = threading.Thread(target=choose, args=("P1",))
    t2 = threading.Thread(target=choose, args=("P2",))
    t1.start(); t2.start(); t1.join(); t2.join()

    wins = [x for x in results.values() if x.ok]
    losses = [x for x in results.values() if not x.ok]
    assert len(wins) == 1, "exactly one concurrent claim must win"
    assert len(losses) == 1 and losses[0].reason == "name-taken"
    win_no = wins[0].acceptance_no
    lose_no = losses[0].acceptance_no
    assert desk.claims["luno"] == win_no
    say("并发结果：%s 抢到 luno（唯一有效绑定）；%s 收到 name-taken 冲突" % (win_no, lose_no))

    alt = losses[0].suggested
    assert alt == "kalo", "the next ranked free public word is kalo, got %r" % alt
    alt_res = desk.choose_pseudonym(lose_no, alt)
    assert alt_res.ok
    assert desk.claims[alt] == lose_no
    say("冲突者 %s 改选榜单下一个无冲突化名 %s（原子再占名）" % (lose_no, alt))

    served: List[Dict[str, str]] = []
    for _ in desk.order:
        cr = desk.call_next(seed.ROOM)
        assert cr.ok, cr.reason
        call = cr.call
        ar = desk.admit(call.ticket, expected_name=call.pseudonym)
        assert ar.ok, ar.reason
        served.append({"acceptance_no": call.acceptance_no, "pseudonym": call.pseudonym,
                       "call_seq": str(call.call_seq), "room": call.room_id})
        say("窗口叫号 第%s号：%s -> %s；核票通过，放行进入 %s"
            % (call.call_seq, call.pseudonym, call.acceptance_no, call.room_id))
        desk.finish_visit(call.acceptance_no)

    assert len(served) == 2
    assert {s["pseudonym"] for s in served} == {"luno", "kalo"}
    dest = desk.destinations()
    assert len(dest["admitted_to_room"]) == 2
    r.facts = {
        "winner": win_no,
        "loser": lose_no,
        "alternative": alt,
        "served": served,
        "luno_claim_holder": win_no,
    }
    say("结论：同名冲突只产生一个持名者；窗口按 FIFO 仍能把下一个"
        "无冲突、票证相符的等候者叫进检查室，两人均完成候检。")
    return r


# ---------------------------------------------------------------- scene 2
def scene_source_withdrawn_quota_kept() -> SceneReport:
    r = SceneReport("source-withdrawn-quota-kept", "场次二：名额保持，词源不再能公开")
    say = r.lines.append
    cat, desk, _tk = _station()
    desk.open_room(seed.ROOM, capacity=1)
    desk.register("Q1")
    desk.register("Q2")
    assert [q["acceptance_no"] for q in desk.queue_snapshot()] == ["Q1", "Q2"]
    assert desk.choose_pseudonym("Q1", "zura").ok
    assert desk.choose_pseudonym("Q2", "luno").ok
    say("两个受理号 Q1/Q2 在等（名额=2）；Q1 选了小组曾公开发布的 zura，Q2 选 luno")

    moved = cat.revoke_publication("zura")
    assert moved == 1
    m2 = cat.publish(reason="alpha-group withdraws zura publication")
    assert m2["revision"] == 2
    upd = desk.ingest_catalog(m2)
    assert upd.recontact == ["Q1"], upd.recontact
    say("词库端发布 rev2：zura 的公开来源撤销，转为组内保护词；变化：%s"
        % ", ".join("%s:%s" % (c["op"], c["word"]) for c in upd.changes))

    queue = desk.queue_snapshot()
    assert [q["acceptance_no"] for q in queue] == ["Q1", "Q2"], "queue quota must be kept"
    assert len(queue) == 2
    assert desk.catalog_revision == 2
    assert "zura" not in desk.public_sheet()
    internal = desk.internal_words()
    assert {"nava", "sele", "zura"} <= set(internal)
    assert not (set(internal) & set(desk.public_sheet()))
    say("名额/受理号仍是 Q1、Q2（序列不变）；访客公开单已无 zura，"
        "内部保护词 %s 均不在访客单" % "、".join(internal))
    say("取号台对 Q1 生成 recontact-required：原名 zura 不得再公开叫号，须重新联系")

    cr = desk.call_next(seed.ROOM)
    assert cr.ok and cr.call.acceptance_no == "Q2" and cr.call.pseudonym == "luno"
    ar = desk.admit(cr.call.ticket, expected_name="luno")
    assert ar.ok
    desk.finish_visit("Q2")
    say("窗口先叫不受影响的 Q2/luno（第%d号），核票放行；Q1 待重新联系" % cr.call.call_seq)

    assert desk.regs["Q1"].needs_recontact
    assert desk.confirm_recontact("Q1") is False, "stale name still non-public -> must rechoose"
    rc = desk.choose_pseudonym("Q1", "miko")
    assert rc.ok, rc.reason
    say("重新联系到 Q1 后，其在当前公开榜单改选 miko（原受理号 Q1 与排队位置保留）")

    cr2 = desk.call_next(seed.ROOM)
    assert cr2.ok and cr2.call.acceptance_no == "Q1" and cr2.call.pseudonym == "miko"
    ar2 = desk.admit(cr2.call.ticket, expected_name="miko")
    assert ar2.ok
    desk.finish_visit("Q1")
    say("Q1 以新化名 miko 被叫号（第%d号）并放行" % cr2.call.call_seq)

    ledger = desk.call_ledger()
    assert all(e["status"] == CALL_ADMITTED for e in ledger)
    assert [e["pseudonym"] for e in ledger] == ["luno", "miko"]
    r.facts = {
        "queue_after_change": [q["acceptance_no"] for q in queue],
        "recontact": upd.recontact,
        "internal_words": internal,
        "calls": [(e["call_seq"], e["acceptance_no"], e["pseudonym"], e["status"]) for e in ledger],
    }
    say("结论：词源退出公开范围只影响该词的新叫号；名额、受理号与队列位置保持，"
        "受影响者经重新联系/改选后照常完成候检，内部词零泄漏。")
    return r


# ---------------------------------------------------------------- scene 3b
def scene_contributor_removal() -> SceneReport:
    r = SceneReport("contributor-removal-shared-survives", "附场：撤掉一个贡献者，共享词不被一起删掉")
    say = r.lines.append
    cat = seed.build_catalog()
    before = cat.device.counts_for("nava ")
    assert before == {"tesi": 2, "sele": 1}, before
    say("撤销前合并计数 nava -> tesi=2（ga 与 gb 各教一次同句 nava tesi），"
        "nava -> sele=1（ga 独有）")

    result = cat.remove_contributor(seed.TOK_GA)
    assert result == "revoked"
    m = cat.publish(reason="contributor ga left the group")
    after = cat.device.counts_for("nava ")
    assert after == {"tesi": 1}, after
    say("ga 离场并按补偿收据精确扣减后：nava -> tesi=1（gb 的共享贡献仍在），"
        "ga 独有的 nava -> sele 一并移除")

    assert "nava" in m["internal_words"], "gb's internal nickname source still protects nava"
    assert "sele" not in m["internal_words"] and "sele" not in m["visitor_words"]
    assert "luno" in m["visitor_words"] and "tesi" in m["visitor_words"]
    assert cat.remove_contributor(seed.TOK_GA) == "already-removed"
    say("ga 独有的 sele 随其贡献消失；共享词 tesi 与公开词 luno 仍在榜单；重复撤销幂等")
    r.facts = {"before_counts": before, "after_counts": after,
               "revision": m["revision"], "internal_words": m["internal_words"]}
    return r


# ---------------------------------------------------------------- scene 3
def scene_holder_left_candidate_kept() -> SceneReport:
    r = SceneReport("holder-left-candidate-kept", "场次三：候选保持，原号持有人离场")
    say = r.lines.append
    cat, desk, _tk = _station()
    desk.open_room(seed.ROOM, capacity=1)
    desk.register("H1")
    desk.register("H2")
    assert desk.choose_pseudonym("H1", "luno").ok
    assert desk.choose_pseudonym("H2", "miko").ok
    rev = cat.latest["revision"]
    say("榜单保持 rev%d（词库无变化）；H1 持 luno、H2 持 miko" % rev)

    cr1 = desk.call_next(seed.ROOM)
    assert cr1.ok and cr1.call.acceptance_no == "H1"
    ticket1 = cr1.call.ticket
    say("窗口叫第%d号 luno（H1），签发当次票" % cr1.call.call_seq)

    left = desk.mark_left("H1")
    assert left["closed_calls"] == [1] and left["released_word"] == "luno"
    assert desk.calls[1].status == CALL_NO_SHOW
    assert cat.latest["revision"] == rev == 1
    assert "luno" in cat.public_words() and "luno" in desk.public_sheet()
    say("H1 未核票即离场：第1号记为 no_show（去向可核），房间等待位释放，luno 化名释放；"
        "词库候选 luno 原样保留")

    cr2 = desk.call_next(seed.ROOM)
    assert cr2.ok and cr2.call.acceptance_no == "H2" and cr2.call.pseudonym == "miko"
    ar2 = desk.admit(cr2.call.ticket, expected_name="miko")
    assert ar2.ok
    desk.finish_visit("H2")
    say("窗口顺延叫 H2/miko（第%d号），核票放行入 R1 并完成" % cr2.call.call_seq)

    desk.register("H3")
    reuse = desk.choose_pseudonym("H3", "luno")
    assert reuse.ok, reuse.reason
    cr3 = desk.call_next(seed.ROOM)
    assert cr3.ok and cr3.call.acceptance_no == "H3" and cr3.call.pseudonym == "luno"
    ar3 = desk.admit(cr3.call.ticket, expected_name="luno")
    assert ar3.ok
    desk.finish_visit("H3")
    say("新受理号 H3 可立即复用仍在候选单上的 luno（第%d号）并放行" % cr3.call.call_seq)

    dest = desk.destinations()
    statuses = [(e["call_seq"], e["acceptance_no"], e["pseudonym"], e["status"], e["destination"])
                for e in desk.call_ledger()]
    assert statuses[0] == (1, "H1", "luno", CALL_NO_SHOW, None)
    assert any(s[0] == 2 and s[3] == CALL_ADMITTED and s[4] == seed.ROOM for s in statuses)
    assert any(s[0] == 3 and s[3] == CALL_ADMITTED for s in statuses)
    r.facts = {
        "ledger": statuses,
        "admitted": dest["admitted_to_room"],
        "not_released": dest["not_released"],
        "luno_reused_by": "H3",
    }
    say("核回去向：第1号 luno/H1 = no_show（未入室）；第2号 miko/H2、第3号 luno/H3 = admitted@R1")
    return r


# ---------------------------------------------------------------- scene 4
def scene_shift_change_one_room() -> SceneReport:
    r = SceneReport("shift-change-one-room", "场次四：换班日只开一间检查室，两个受理号等待")
    say = r.lines.append
    cat, desk, ticket_key = _station(grace=300.0)
    desk.register("S01", user_id="s01")
    desk.register("S02", user_id="s02")
    assert desk.choose_pseudonym("S01", "luno").ok
    assert desk.choose_pseudonym("S02", "kalo").ok
    say("换班当天：仅 R1 一间检查室；受理号 S01（化名 luno）、S02（化名 kalo）已在等待")

    early = desk.call_next(seed.ROOM)
    assert not early.ok and early.reason == "room-not-open"
    say("房间尚未确认可接待时，窗口不发出公开叫号（call_next -> room-not-open）")

    desk.open_room(seed.ROOM, capacity=1)
    cr1 = desk.call_next(seed.ROOM)
    assert cr1.ok and cr1.call.acceptance_no == "S01" and cr1.call.pseudonym == "luno"
    say("R1 开放且空槽：发出可用公开叫号 第%d号 luno/S01，票已绑定" % cr1.call.call_seq)

    blocked = desk.call_next(seed.ROOM)
    assert not blocked.ok and blocked.reason == "room-at-capacity"
    say("R1 容量1且已有一笔未核叫号占槽：第二笔叫号被 capacity 闸门挡住（确认能接待才发号）")

    t1 = cr1.call.ticket
    tampered = t1[:-1] + ("0" if t1[-1] != "0" else "1")
    wrong_key_claims = {
        "typ": "hall-call-v1", "shift": cat.shift_id, "call_seq": cr1.call.call_seq,
        "acceptance_no": "S01", "pseudonym": "luno", "room_id": seed.ROOM,
        "exp": 9_999_999_999, "nonce": "fake",
    }
    forged = issue_ticket(b"wrong-station-key-0123456789abcdef", wrong_key_claims)

    attempts = {
        "篡改签名票": desk.admit(tampered, expected_name="luno"),
        "伪造密钥票": desk.admit(forged, expected_name="luno"),
        "报错化名(nava为内部词)": desk.admit(t1, expected_name="nava"),
        "报错房间": desk.admit(t1, room_id="R2"),
    }
    assert all(not a.ok for a in attempts.values())
    assert attempts["篡改签名票"].reason == "bad-ticket"
    assert attempts["伪造密钥票"].reason == "bad-ticket"
    assert attempts["报错化名(nava为内部词)"].reason == "name-mismatch"
    assert attempts["报错房间"].reason == "wrong-room"
    say("防错人核验全部拦下：篡改票/伪造票 -> bad-ticket；报出 nava（内部排除词）"
        "-> name-mismatch；错房间 -> wrong-room，均不放行且留审计")

    ok1 = desk.admit(t1, expected_name="luno")
    assert ok1.ok and ok1.destination == seed.ROOM
    say("本人持真票、化名与叫号一致：核票放行 S01/luno 进入 R1（第1号去向 admitted@R1）")

    replay = desk.admit(t1, expected_name="luno")
    assert not replay.ok and replay.reason == "already-resolved"
    say("同一张票再次使用 -> already-resolved（一次性票，防一人两票/重复进入）")
    desk.finish_visit("S01")
    say("S01 检查完成，R1 空出、luno 绑定解除")

    cr2 = desk.call_next(seed.ROOM)
    assert cr2.ok and cr2.call.acceptance_no == "S02" and cr2.call.pseudonym == "kalo"
    ok2 = desk.admit(cr2.call.ticket, expected_name="kalo")
    assert ok2.ok and ok2.destination == seed.ROOM
    desk.finish_visit("S02")
    say("R1 确认可接待后叫 S02/kalo（第%d号），核票放行并完成" % cr2.call.call_seq)

    dest = desk.destinations()
    assert len(dest["admitted_to_room"]) == 2
    assert dest["not_released"] == [] and dest["outstanding"] == []
    rejected = [e for e in desk.events if e["type"] == "admit-rejected"]
    assert len(rejected) >= 4
    sheet = desk.public_sheet()
    assert not (set(desk.internal_words()) & set(sheet))
    r.facts = {
        "admitted": dest["admitted_to_room"],
        "rejected_attempts": [a.reason for a in attempts.values()] + ["already-resolved"],
        "audit_events": len(desk.events),
        "room_final": desk.room_status(seed.ROOM),
    }
    say("换班场次完成：两位等候者全部经‘占名→有室才叫→三向核票→一次性放行’完成；"
        "错人/假票/重放后果在门口被防住。")
    return r


# ---------------------------------------------------------------- scene 5
def scene_call_grace_policy() -> SceneReport:
    r = SceneReport("call-grace-policy", "政策场：原号码何时仍可兑、何时必须重新联系")
    say = r.lines.append
    clk = FakeClock(start=1_000_000.0)
    cat = seed.build_catalog(clock=clk)
    ticket_key = seal.new_key()
    desk = NumberDesk(cat.key, ticket_key=ticket_key, shift_id=cat.shift_id,
                      ticket_grace=10.0, clock=clk)
    desk.ingest_catalog(cat.latest)
    desk.open_room(seed.ROOM)
    desk.register("G1")
    assert desk.choose_pseudonym("G1", "luno").ok
    cr = desk.call_next(seed.ROOM)
    assert cr.ok
    say("第%d号 luno/G1 叫出，宽限 10 秒；宽限内原票始终可兑" % cr.call.call_seq)

    ok_in_grace = desk.admit(cr.call.ticket, expected_name="luno")
    # We have not advanced the clock, so this would admit; instead model the
    # holder arriving just after the deadline on a fresh call flow below.
    assert ok_in_grace.ok
    desk.finish_visit("G1")
    say("（宽限内演示）持票即验即放，原号码有效")

    # New engagement: call again, let the grace expire without verification.
    desk.register("G2")
    assert desk.choose_pseudonym("G2", "tesi").ok
    cr2 = desk.call_next(seed.ROOM)
    assert cr2.ok and cr2.call.pseudonym == "tesi"
    clk.advance(11)
    late = desk.admit(cr2.call.ticket, expected_name="tesi")
    assert not late.ok and late.reason == "expired"
    assert desk.calls[cr2.call.call_seq].status == "lapsed"
    assert desk.regs["G2"].needs_recontact
    say("时钟越过宽限：旧票核验 -> expired，第%d号记 lapsed，G2 进入必须重新联系状态"
        % cr2.call.call_seq)

    assert desk.confirm_recontact("G2") is True
    cr3 = desk.call_next(seed.ROOM)
    assert cr3.ok and cr3.call.call_seq == cr2.call.call_seq + 1
    again = desk.admit(cr3.call.ticket, expected_name="tesi")
    assert again.ok
    desk.finish_visit("G2")
    say("重新联系并确认仍在等候后，原受理号 G2 可重新叫号（新票、新宽限）并放行")
    r.facts = {
        "grace_seconds": 10.0,
        "expired_call": cr2.call.call_seq,
        "renewed_call": cr3.call.call_seq,
        "first_in_grace_admitted": ok_in_grace.ok,
        "renewed_admitted": again.ok,
    }
    return r


SCENARIOS: List[Callable[[], SceneReport]] = [
    scene_duplicate_choice,
    scene_source_withdrawn_quota_kept,
    scene_contributor_removal,
    scene_holder_left_candidate_kept,
    scene_shift_change_one_room,
    scene_call_grace_policy,
]


def run_all() -> List[SceneReport]:
    return [fn() for fn in SCENARIOS]
