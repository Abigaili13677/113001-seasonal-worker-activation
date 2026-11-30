"""个人现场签到资格的时间占用与排队。

规则按“先确认先得”执行：

* 两家单位可以先后把排班递给同一个人，但在本人确认之前，它们都只是待选
  班次，不构成已开通的现场签到资格。
* 本人确认第一份排班后，它先占用；另一份即使核验通过也要等改期或原单位
  释放，轮到它时才能由本人确认并开通新班。
* 同一时段不得给同一个人开通两份首班。已确认或已上岗、且时段重叠的记录
  会挡住其余记录，使它们停在“待排班”。
* 结束时刻不计入有效时段，[45, 65) 与 [65, 82) 不冲突。
"""
from .hire import BLOCKING_STATUSES, Hire
from .store import RuleError, overlaps


class ShiftService:
    def __init__(self, service):
        self.service = service

    @property
    def hires(self):
        return self.service.hires

    def entries_for(self, worker, exclude=None):
        return [hire for hire in self.hires.values()
                if hire.worker == worker and hire.id != exclude
                and hire.status in BLOCKING_STATUSES and hire.shift is not None]

    def claimed(self, worker, window, exclude=None):
        """已确认或已上岗、且与 window 重叠的记录。"""
        return [hire for hire in self.entries_for(worker, exclude)
                if _claimed(hire) and overlaps(window, hire.window())]

    def blockers(self, probe):
        """挡住 `probe` 的记录：已确认或已上岗，且排在它之前。

        未确认的待选班次不算挡，所以两家可以先后递班；本人一确认，后确认
        的才停到待排班。
        """
        return sorted((hire for hire in
                       self.claimed(probe.worker, probe.window(),
                                    exclude=probe.id)
                       if hire.order_key() < probe.order_key()),
                      key=lambda item: item.order_key())

    def allocate(self, hire):
        """按当前资料给一条处理记录定状态。

        已上岗的记录不再降级；确认过的看是否被更早的确认占住。
        """
        hire.blocked_by = None
        if not hire.verified:
            hire.status = 'pending_verification'
            return hire
        if hire.status == 'released':
            return hire
        if hire.started:
            hire.status = 'active'
            return hire
        blockers = self.blockers(hire)
        if blockers:
            hire.status = 'waiting'
            hire.blocked_by = blockers[0].id
        elif hire.confirm_seq is not None:
            hire.status = 'confirmed'
        else:
            hire.status = 'ready'
        return hire

    def phantom(self, hire, window, confirm_seq=None):
        """生成只用于试算的副本，绝不改动已保存记录。"""
        return Hire(
            id=hire.id, voucher=hire.voucher, requested=hire.requested,
            employer=hire.employer, roster=hire.roster, site=hire.site,
            role=hire.role, shift=tuple(window), proof=hire.proof,
            described_as=hire.described_as, worker=hire.worker,
            status=hire.status, blocked_by=hire.blocked_by,
            started=hire.started, accept_seq=hire.accept_seq,
            confirm_seq=confirm_seq, release_seq=hire.release_seq,
            created_at=hire.created_at, events=list(hire.events))

    def check(self, hire, window, confirm_seq=None):
        """试算该时段能否由本人确认/开通；返回挡在前面的记录。"""
        return self.blockers(self.phantom(hire, window, confirm_seq))

    def check_confirm(self, hire, confirm_seq):
        """试算本人现在确认这条排班会不会和已确认的班冲突。"""
        return self.check(hire, hire.window(), confirm_seq=confirm_seq)

    def after_window(self, hire, window, confirm_seq=None):
        """改期后重新排队：没有新确认序号时排在已有确认记录之后。"""
        if confirm_seq is None:
            confirm_seq = max((item.confirm_seq or 0 for item in
                               self.entries_for(hire.worker, exclude=hire.id)),
                              default=0) + 1
        return self.phantom(hire, window, confirm_seq=confirm_seq)

    def require_clear(self, hire, window, confirm_seq=None):
        """改期能否被受理：只拦下会与已确认排班重叠的目标时段。"""
        period = self.after_window(hire, window, confirm_seq)
        blockers = self.blockers(period)
        if blockers:
            names = '、'.join(item.id for item in blockers)
            raise RuleError(
                f'该时段仍被 {names} 占用；需等对方改期或原单位释放后才能开始新班')
        return True

    def refresh_worker(self, worker):
        """排班变化后重算该人的全部记录，返回有变化的编号。"""
        changed = []
        for hire in sorted(self.entries_for(worker),
                           key=lambda item: item.order_key()):
            before = hire.status, hire.blocked_by
            self.allocate(hire)
            if (hire.status, hire.blocked_by) != before:
                changed.append(hire.id)
        return changed

    def progress(self, hire):
        """工作台上的排班进度说明；与身份待确认分开显示。"""
        if hire.status == 'waiting' and hire.blocked_by:
            blocker = self.hires.get(hire.blocked_by)
            if blocker is not None:
                return (f'待排班：等 {blocker.employer} 的 {blocker.id} '
                        '改期或释放')
        if hire.status == 'active' and hire.shift:
            start, end = hire.shift
            return f'已开通 {start}-{end} 首班'
        return hire.label


def _claimed(hire):
    return hire.started or hire.confirm_seq is not None
