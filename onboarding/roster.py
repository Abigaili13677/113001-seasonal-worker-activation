"""名册中的聘用、班次申请与改期链。

名册记录由各用工单位登记；`amends` 指向被本次改期取代的记录。办理报到时
一律落在改期链末端，避免按已经改掉的旧时段错误占位。
"""
from .store import DecisionError, RuleError, shift_window


def _load(store, roster_id):
    if roster_id not in store.roster:
        raise RuleError(f'不存在的名册记录 {roster_id}')
    record = store.roster[roster_id]
    for field in ('employer', 'voucher'):
        value = record.get(field)
        if not isinstance(value, str) or not value:
            raise RuleError(f'名册记录 {roster_id} 缺少 {field}')
    window = shift_window(record)
    return record, window


def successors(store, roster_id):
    return [record for record in store.roster.values()
            if record.get('amends') == roster_id]


def effective_entry(store, roster_id):
    """返回 (改期链末端记录, 有效时段, 经过的记录编号)。"""
    trail = []
    seen = []
    current_id = roster_id
    while True:
        if current_id in seen:
            raise RuleError(f'名册记录 {roster_id} 的改期关系成环')
        seen.append(current_id)
        trail.append(current_id)
        record, window = _load(store, current_id)
        later = successors(store, current_id)
        if not later:
            return record, window, trail
        if len(later) > 1:
            names = '、'.join(item['id'] for item in later)
            raise DecisionError(
                f'名册记录 {current_id} 存在多个改期（{names}），需要现场确认以哪份为准')
        replacement = later[0]
        next_record, _ = _load(store, replacement['id'])
        if next_record.get('employer') != record.get('employer'):
            raise RuleError(f'名册记录 {replacement["id"]} 的改期跨越了用工单位')
        if next_record.get('voucher') != record.get('voucher'):
            raise RuleError(f'名册记录 {replacement["id"]} 的改期更换了凭条')
        current_id = replacement['id']

