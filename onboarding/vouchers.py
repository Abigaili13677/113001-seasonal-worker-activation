"""凭条互斥、补发解析与现场核验结论。"""
from dataclasses import dataclass

from .store import RuleError, proof_is_valid


def resolve_card(store, voucher_id):
    """沿着 `replaced_by` 找到凭条当前仍然有效的号。

    补发后旧号失效：旧号只能用于查回原处理记录，不能再据以开通。
    """
    if voucher_id not in store.vouchers:
        raise RuleError(f'不存在的凭条 {voucher_id}')
    seen = []
    current = store.vouchers[voucher_id]
    while True:
        name = current['id']
        if name in seen:
            raise RuleError(f'凭条 {voucher_id} 的补发关系成环')
        seen.append(name)
        replacement = current.get('replaced_by')
        if replacement is None:
            return current
        if replacement not in store.vouchers:
            raise RuleError(f'凭条 {name} 的补发目标 {replacement} 不存在')
        nxt = store.vouchers[replacement]
        if nxt.get('employer') != current.get('employer'):
            raise RuleError(f'凭条 {name} 的补发目标不是同一发放单位')
        current = nxt


def active_card(store, voucher_id):
    """返回凭条当前有效的记录；递交的号已被补发时在这里露出当前号。"""
    return resolve_card(store, voucher_id)


@dataclass(frozen=True)
class StaffCard:
    """一次现场核验关联的凭条。

    `vouchers` 是该次核验关联的全部凭条当前号（按资料顺序）。两张分属不同
    单位、姓名又对得上的凭条，可以经同一次核验关联到同一位员工；但在本人
    同意对应单位之前，各单位仍只能查本单位进度。
    """

    proof: str
    person: str
    vouchers: tuple
    valid_until: int | None

    @property
    def primary(self):
        return self.vouchers[0]

    def covers(self, voucher_id):
        return voucher_id in self.vouchers


def _proof_window(store, proof):
    proof_id = proof.get('id')
    person = proof.get('person')
    if not isinstance(person, str) or not person:
        raise RuleError(f'现场核验 {proof_id} 没有确定人员')
    entries = proof.get('vouchers')
    if not isinstance(entries, (list, tuple)) or not entries:
        raise RuleError(f'现场核验 {proof_id} 没有关联凭条')
    vouchers = []
    for voucher_id in entries:
        if not isinstance(voucher_id, str) or not voucher_id:
            raise RuleError(f'现场核验 {proof_id} 含无效凭条号')
        current = active_card(store, voucher_id)
        if current['id'] not in vouchers:
            vouchers.append(current['id'])
    return StaffCard(proof_id, person, tuple(vouchers),
                     proof.get('valid_until'))


def card_for_proof(store, proof_id, at):
    """取出某次现场核验，并确认它在业务时刻 at 仍然有效。"""
    proof = store.proofs.get(proof_id)
    if proof is None:
        raise RuleError(f'不存在的现场核验 {proof_id}')
    card = _proof_window(store, proof)
    if not proof_is_valid(proof, at):
        raise RuleError(
            f'现场核验 {proof_id} 已于第 {card.valid_until} 分钟失效，'
            '需要重新核验后才能开通')
    return card


def card_for(store, proof_id, voucher_id, at):
    """在指定核验里取出凭条，并确认该凭条确实由这次核验覆盖。"""
    card = card_for_proof(store, proof_id, at)
    current = active_card(store, voucher_id)
    if not card.covers(current['id']):
        raise RuleError(
            f'凭条 {voucher_id} 不在现场核验 {proof_id} 的结论中，不能据此开通')
    return card, current
