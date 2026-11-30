"""报到核验、个人档案、第二份聘用与首班开通。"""
from pathlib import Path

from .hire import STATUS_LABELS, Hire, load_workbook, save_workbook
from .roster import effective_entry
from .shift import ShiftService
from .store import (DecisionError, RuleError, Store, check_window,
                    overlaps)
from .vouchers import active_card, card_for, card_for_proof

STATUS_ORDER = list(STATUS_LABELS)


class OnboardingService:
    """把三个来源和现场工作簿合成一套可以实际办理的流程。

    一张凭条在本单位只有一条处理记录；再次递交（包括补发前的旧号）返回
    同一条记录和当前排班进度。两家单位各自保留自己的处理记录。
    """

    def __init__(self, directory, workbook=None):
        self.store = Store(directory)
        self.shifts = ShiftService(self)
        self.workbook = Path(workbook) if workbook is not None else None
        self.hires = {}
        self.workers = {}
        self.seq = 0
        if self.workbook is not None:
            self._restore()

    # ------------------------------------------------------------------ 装载
    def _restore(self):
        data = load_workbook(self.workbook)
        records = [Hire.from_dict(item) for item in data['hires']]
        self.workers = {name: dict(profile)
                        for name, profile in data['workers'].items()}
        self.dropped = [item.id for item in records
                        if item.voucher not in self.store.vouchers]
        records = [item for item in records
                   if item.voucher in self.store.vouchers]
        for hire in records:
            if hire.id in self.hires:
                raise RuleError(f'工作簿含重复处理记录 {hire.id}')
            self.hires[hire.id] = hire
        self.seq = max([data['seq'],
                        *(item.get('seq', 0) for hire in records
                          for item in hire.events)], default=0)
        for hire in self.hires.values():
            self.shifts.allocate(hire)
        for worker in {hire.worker for hire in records if hire.worker}:
            self.shifts.refresh_worker(worker)
        self._persist()

    def _persist(self):
        if self.workbook is not None:
            save_workbook(self.workbook, self.hires.values(), self.workers,
                          self.seq)

    def _next_seq(self):
        self.seq += 1
        return self.seq

    def _event(self, hire, kind, at, **detail):
        hire.events.append({'seq': self._next_seq(), 'at': at,
                            'kind': kind, **detail})

    # ------------------------------------------------------------------ 查询
    def _record(self, hire_id):
        hire = self.hires.get(hire_id)
        if hire is None:
            raise RuleError(f'不存在的处理记录 {hire_id}')
        return hire

    def _unit_records(self, employer):
        if not isinstance(employer, str) or not employer:
            raise RuleError('必须给出来访单位')
        return [hire for hire in self.hires.values()
                if hire.employer == employer]

    def view(self, hire_id):
        """单条处理记录，含工作台进度说明。"""
        hire = self._record(hire_id)
        data = hire.to_dict()
        data['label'] = hire.label
        data['progress'] = self.shifts.progress(hire)
        return data

    def lookup(self, voucher_id, employer=None):
        """查回一张凭条在原单位的处理结果；递交旧号也查回原记录。

        给定 `employer` 时只返回该单位的记录；另一单位的合同或证明不对外
        开放，因此不会因为一张凭条把另一家的记录带出来。同名但尚未核验的
        凭条没有记录，返回空列表，留待处理。
        """
        current = active_card(self.store, voucher_id)
        found = []
        for hire in self.hires.values():
            if employer is not None and hire.employer != employer:
                continue
            if voucher_id in (hire.voucher, hire.requested) or \
                    current['id'] == hire.voucher:
                found.append(self.view(hire.id))
        return found

    def workstation(self, employer):
        """本单位工作台：待确认身份与待排班分开列出。"""
        records = [self.view(hire.id) for hire in self._unit_records(employer)]
        groups = {status: [] for status in STATUS_ORDER}
        for item in records:
            groups[item['status']].append(item)
        return {
            'employer': employer,
            'total': len(records),
            'pending_verification': groups['pending_verification'],
            'waiting': groups['waiting'],
            'ready': groups['ready'],
            'confirmed': groups['confirmed'],
            'active': groups['active'],
            'released': groups['released'],
        }

    # ------------------------------------------------------------- 现场核验
    def identify(self, proof_id, at):
        """现场核验：把核验覆盖的凭条关联到同一位员工，只建一个档案。"""
        card = card_for_proof(self.store, proof_id, at)
        self._remember_card(card)
        covered = []
        for hire in self.hires.values():
            if hire.voucher not in card.vouchers:
                continue
            if hire.worker is not None and hire.worker != card.person:
                raise RuleError(
                    f'凭条 {hire.voucher} 已关联到另一份个人档案，不能重复认领')
            if hire.worker is None:
                self._attach_worker(hire, card, at)
                covered.append(hire.id)
        for worker in {self.hires[item].worker for item in covered}:
            self.shifts.refresh_worker(worker)
        self._persist()
        return {
            'worker': card.person,
            'vouchers': list(card.vouchers),
            'covered': covered,
            'claimable': self.claimable(card.person),
        }

    def _remember_card(self, card):
        profile = self.workers.setdefault(card.person, {
            'worker': card.person, 'proofs': [], 'vouchers': [], 'hires': []})
        if card.proof not in profile['proofs']:
            profile['proofs'].append(card.proof)
        for voucher in card.vouchers:
            if voucher not in profile['vouchers']:
                profile['vouchers'].append(voucher)
        return profile

    def _attach_worker(self, hire, card, at):
        """把一条待确认记录关联到个人档案；同一张凭条不得归到两个人。"""
        if hire.worker is not None and hire.worker != card.person:
            raise RuleError(
                f'凭条 {hire.voucher} 已关联到另一份个人档案，不能重复认领')
        if hire.worker == card.person:
            return hire
        hire.worker = card.person
        hire.proof = card.proof
        hire.described_as = self._voucher_name(hire.voucher)
        profile = self._remember_card(card)
        profile['hires'] = self._append(profile['hires'], hire.id)
        self._event(hire, 'verified', at, proof=card.proof, person=card.person)
        self.shifts.allocate(hire)
        return hire

    @staticmethod
    def _append(items, value):
        return items if value in items else items + [value]

    def _voucher_name(self, voucher_id):
        return self.store.vouchers.get(voucher_id, {}).get('name_hint')

    def profile(self, worker):
        data = self.workers.get(worker)
        if data is None:
            raise RuleError(f'不存在的个人档案 {worker}')
        result = dict(data)
        result['hires'] = [self.view(hire_id) for hire_id in data['hires']]
        result['claimable'] = self.claimable(worker)
        return result

    def claimable(self, worker):
        """该人已被核验覆盖、但还没有登记聘用的凭条。"""
        profile = self.workers.get(worker)
        if profile is None:
            raise RuleError(f'不存在的个人档案 {worker}')
        claimed = {hire.voucher for hire in self.hires.values()
                   if hire.worker == worker}
        return [voucher for voucher in profile['vouchers']
                if voucher not in claimed]

    # ------------------------------------------------------------------ 受理
    def intake(self, voucher_id, at, proof_id=None, roster_id=None,
               employer=None):
        """凭条报到，返回 (处理记录, 是否新建)。

        现场核验前也可以先把凭条收下，此时记录停在待确认身份；核验后由
        `identify` 关联到个人档案。补发后的旧号不能开通，只用于查回原记录；
        新号逐张建立本单位的处理记录，另一家单位的记录互不覆盖。
        """
        card = None
        if proof_id is not None:
            card, current = card_for(self.store, proof_id, voucher_id, at)
        else:
            current = active_card(self.store, voucher_id)
        voucher = current['id']
        stale = voucher_id != voucher
        issued_by = current.get('employer')
        if employer is not None and employer != issued_by:
            raise RuleError(
                f'凭条 {voucher} 由 {issued_by} 发放，不能用于 {employer} 的聘用')
        if roster_id is not None:
            roster, window, _ = effective_entry(self.store, roster_id)
            self._check_roster(roster, voucher, issued_by, roster_id)
        else:
            roster, window = self._match_roster(voucher)
        unit = roster.get('employer') if roster else issued_by
        if employer is not None and unit != employer:
            raise RuleError(f'凭条 {voucher} 不能用于 {employer} 的聘用')

        existing = self._existing(voucher, unit)
        if existing is not None:
            if card is not None and not existing.verified:
                self._attach_worker(existing, card, at)
                self.shifts.refresh_worker(card.person)
                self._persist()
            return existing, False
        if stale:
            raise RuleError(
                f'凭条 {voucher_id} 已补发为 {voucher}，旧号不能再开通；'
                f'请用新号 {voucher} 递交报到')

        hire = Hire(
            id=f'{unit}:{voucher}', voucher=voucher, requested=voucher_id,
            employer=unit,
            roster=roster['id'] if roster else None,
            site=roster.get('site') if roster else None,
            role=roster.get('role') if roster else None,
            shift=window, described_as=current.get('name_hint'),
            accept_seq=self._next_seq(), created_at=at)
        self._event(hire, 'intake', at, voucher=voucher,
                    proof=card.proof if card else None,
                    roster=hire.roster, submitted=voucher_id)
        self.hires[hire.id] = hire
        if card is not None:
            self._attach_worker(hire, card, at)
        else:
            self.shifts.allocate(hire)
        self._event(hire, 'allocated', at, status=hire.status,
                    blocked_by=hire.blocked_by)
        self._persist()
        return hire, True

    def _check_roster(self, roster, voucher, issued_by, roster_id):
        if roster.get('voucher') != voucher:
            raise RuleError(
                f'名册记录 {roster_id} 对应凭条 {roster.get("voucher")}，'
                f'与递交的 {voucher} 不一致')
        if roster.get('employer') != issued_by:
            raise RuleError(
                f'凭条 {voucher} 的发放单位与名册记录 {roster["id"]} 的用工单位不一致')

    def _match_roster(self, voucher):
        """没指定名册时，按凭条找唯一一份仍然有效的班次。"""
        matches = []
        for roster_id in self.store.roster:
            record = self.store.roster[roster_id]
            if record.get('voucher') != voucher:
                continue
            if any(item.get('amends') == roster_id
                   for item in self.store.roster.values()):
                continue
            effective, window, _ = effective_entry(self.store, roster_id)
            if effective['id'] not in [item[0]['id'] for item in matches]:
                matches.append((effective, window))
        if not matches:
            raise RuleError(
                f'凭条 {voucher} 还没有有效的排队班次，需先由用工单位登记聘用与班次')
        if len(matches) > 1:
            names = '、'.join(item[0]['id'] for item in matches)
            raise DecisionError(f'凭条 {voucher} 对应多份有效班次（{names}），需要指定')
        return matches[0]

    def _existing(self, voucher, employer):
        """本单位对这张凭条已有处理记录时，重复递交返回原记录。"""
        return self.hires.get(f'{employer}:{voucher}')

    # -------------------------------------------------------------- 第二份聘用
    def amend(self, hire_id, roster_id, at):
        """按名册里的改期记录调整排班；不新建第二份处理记录。"""
        hire = self._record(hire_id)
        roster, window, _ = effective_entry(self.store, roster_id)
        if roster.get('voucher') != hire.voucher:
            raise RuleError(f'名册记录 {roster_id} 不属于凭条 {hire.voucher}')
        if roster.get('employer') != hire.employer:
            raise RuleError(f'名册记录 {roster_id} 属于另一家单位')
        if roster['id'] == hire.roster:
            return hire
        if hire.worker:
            self.shifts.require_clear(hire, window)
        hire.roster = roster['id']
        hire.site = roster.get('site')
        hire.role = roster.get('role')
        hire.shift = window
        hire.confirm_seq = None
        hire.release_seq = None
        self.shifts.allocate(hire)
        if hire.worker:
            self.shifts.refresh_worker(hire.worker)
        self._event(hire, 'amended', at, roster=roster['id'], shift=list(window))
        self._persist()
        return hire

    def reschedule(self, hire_id, start, end, at):
        """现场直接改期；改期后原确认失效，需要本人重新确认。"""
        hire = self._record(hire_id)
        window = check_window(start, end)
        if hire.shift == window:
            return hire
        if hire.worker:
            self.shifts.require_clear(hire, window)
        hire.shift = window
        hire.roster = None
        hire.confirm_seq = None
        hire.release_seq = None
        self.shifts.allocate(hire)
        if hire.worker:
            self.shifts.refresh_worker(hire.worker)
        self._event(hire, 'rescheduled', at, shift=list(window))
        self._persist()
        return hire

    def release(self, hire_id, at):
        """用工单位释放已占用的排班；排队者按先后自动补位。"""
        hire = self._record(hire_id)
        if hire.status == 'released':
            return hire
        hire.release_seq = self._next_seq()
        hire.status = 'released'
        hire.blocked_by = None
        if hire.worker:
            self.shifts.refresh_worker(hire.worker)
        self._event(hire, 'released', at, release_seq=hire.release_seq)
        self._persist()
        return hire

    # ------------------------------------------------------------------ 确认
    def confirm(self, hire_id, at, worker):
        """本人在工作台确认排班，确定先上哪一班。"""
        hire = self._record(hire_id)
        if hire.worker != worker:
            raise RuleError(f'处理记录 {hire_id} 不属于该员工')
        if hire.status == 'released':
            raise RuleError(f'处理记录 {hire_id} 已释放，不能再确认')
        if hire.confirm_seq is not None:
            return hire
        if hire.status == 'pending_verification':
            raise RuleError(f'处理记录 {hire_id} 还未完成身份核验')
        if hire.confirm_seq is None:
            blockers = self.shifts.check_confirm(hire, self.seq + 1)
            if blockers:
                names = '、'.join(item.id for item in blockers)
                raise RuleError(
                    f'排班冲突：该时段仍被 {names} 占用，'
                    '需等对方改期或原单位释放')
            hire.confirm_seq = self._next_seq()
            self._event(hire, 'confirmed', at, confirm_seq=hire.confirm_seq)
        self.shifts.refresh_worker(hire.worker)
        self._persist()
        return hire

    def start(self, hire_id, at, worker):
        """开通首次上岗；同一时段不得给同一个人开出第二份。"""
        hire = self._record(hire_id)
        if hire.worker != worker:
            raise RuleError(f'处理记录 {hire_id} 不属于该员工')
        if hire.started:
            return hire
        if hire.status not in ('ready', 'confirmed'):
            raise RuleError(f'处理记录 {hire_id} 当前为{hire.label}，还不能开通上岗')
        confirm_seq = hire.confirm_seq
        if confirm_seq is None:
            confirm_seq = self.seq + 1
        blockers = self.shifts.check(hire, hire.window(), confirm_seq=confirm_seq)
        if blockers:
            names = '、'.join(item.id for item in blockers)
            start, end = hire.window()
            raise RuleError(
                f'同一时段 {start}-{end} 仍被 {names} 占用，'
                '不能重复开通本人在场签到资格')
        for other in self.shifts.entries_for(hire.worker, exclude=hire.id):
            if not other.started:
                continue
            if overlaps(hire.window(), other.window()):
                raise RuleError(
                    f'本人已由 {other.employer} 的 {other.id} 在同一时段开通首班，'
                    '第二份需先改期或由原单位释放')
        if hire.confirm_seq is None:
            hire.confirm_seq = self._next_seq()
            self._event(hire, 'confirmed', at, confirm_seq=hire.confirm_seq)
        hire.started = True
        hire.status = 'active'
        hire.blocked_by = None
        self._event(hire, 'started', at)
        self.shifts.refresh_worker(hire.worker)
        self._persist()
        return hire
