"""只读装载三个来源，并提供统一的业务时段判定。"""
import json
import math
from pathlib import Path


class RuleError(ValueError):
    """请求违反报到、核验或排班规则，业务未受理。"""


class DecisionError(RuleError):
    """请求可以受理，但按当前资料不能当场决断，需要人工处理。"""


def check_window(start, end):
    """校验并返回半开时段 [start, end)；end 为 None 表示尚未登记结束。"""
    if not isinstance(start, int) or isinstance(start, bool) or start < 0:
        raise RuleError('班次开始时刻必须是非负整数')
    if end is not None:
        if not isinstance(end, int) or isinstance(end, bool):
            raise RuleError('班次结束时刻必须是整数或留空')
        if end < 0:
            raise RuleError('班次结束时刻不能为负')
        if end <= start:
            raise RuleError('班次结束时刻必须晚于开始时刻；结束时刻不计入有效时段')
    return start, end


def shift_window(record):
    shift = record.get('shift')
    if not isinstance(shift, (list, tuple)) or len(shift) != 2:
        raise RuleError(f'{record.get("id", "记录")} 的班次应为 [开始, 结束]')
    return check_window(shift[0], shift[1])


def _end(window):
    return math.inf if window[1] is None else window[1]


def overlaps(left, right):
    """半开区间是否重叠。任一端点落在对方结束时刻不算冲突。"""
    return left[0] < _end(right) and right[0] < _end(left)


def proof_is_valid(proof, at):
    """证明的结束时刻不计入有效期；未登记结束时间表示仍然有效。"""
    if not isinstance(at, int) or isinstance(at, bool) or at < 0:
        raise RuleError('业务时刻必须是非负整数')
    until = proof.get('valid_until')
    if until is None:
        return True
    if not isinstance(until, int) or isinstance(until, bool) or until < 0:
        raise RuleError(f'现场核验 {proof.get("id")} 的有效期无效')
    return at < until


class Store:
    """把 `vouchers.json`、`proofs.json`、`roster.json` 按编号索引。"""

    SOURCES = ('vouchers', 'proofs', 'roster')

    def __init__(self, directory):
        self.directory = Path(directory)
        data = {}
        for name in self.SOURCES:
            data[name] = self._load(self.directory / f'{name}.json')
        self.vouchers = data['vouchers']
        self.proofs = data['proofs']
        self.roster = data['roster']

    @staticmethod
    def _load(path):
        try:
            records = json.loads(path.read_text(encoding='utf-8'))
        except OSError as error:
            raise RuleError(f'无法读取 {path.name}：{error}') from error
        except json.JSONDecodeError as error:
            raise RuleError(f'{path.name} 不是有效 JSON：{error}') from error
        if not isinstance(records, list):
            raise RuleError(f'{path.name} 应为记录数组')
        indexed = {}
        for record in records:
            if not isinstance(record, dict):
                raise RuleError(f'{path.name} 含非对象记录')
            name = record.get('id')
            if not isinstance(name, str) or not name:
                raise RuleError(f'{path.name} 含无效编号')
            if name in indexed:
                raise RuleError(f'{path.name} 含重复编号 {name}')
            indexed[name] = record
        return indexed
