"""报到处理记录的状态、持久化与幂等语义。"""
import json
from dataclasses import dataclass, field
from pathlib import Path

from .store import RuleError, shift_window

# 工作台按这些状态分开显示：身份待确认、待本人确认排班、待排班不是一回事。
STATUS_LABELS = {
    'pending_verification': '待确认身份',
    'waiting': '待排班',
    'ready': '待本人确认',
    'confirmed': '待上岗',
    'active': '在岗',
    'released': '已释放',
}

# 只要本人尚未退掉（未释放），这条记录就仍参与同人同时段的排班判定。
BLOCKING_STATUSES = ('ready', 'waiting', 'confirmed', 'active')


@dataclass
class Hire:
    """一张凭条在本单位的一次报到处理记录。

    `voucher` 是经补发解析后的当前凭条号，`requested` 是当时递交的号。
    两个号都保留，旧号再次提交时据此查回原记录与当前排班进度。

    `accept_seq` 是本条记录被受理的先后（一次现场办理可同时受理多张凭条，
    它们取同一个序号）；`confirm_seq` 是本人确认第一份排班的先后；
    `release_seq` 是原单位释放的先后。前两个序号决定同一时段谁先占用。
    """

    id: str
    voucher: str
    requested: str
    employer: str
    roster: str | None = None
    site: str | None = None
    role: str | None = None
    shift: tuple | None = None
    proof: str | None = None
    described_as: str | None = None
    worker: str | None = None
    status: str = 'pending_verification'
    blocked_by: str | None = None
    started: bool = False
    accept_seq: int | None = None
    confirm_seq: int | None = None
    release_seq: int | None = None
    created_at: int = 0
    events: list = field(default_factory=list)

    @property
    def label(self):
        return STATUS_LABELS[self.status]

    @property
    def verified(self):
        return self.worker is not None

    def window(self):
        if self.shift is None:
            raise RuleError(f'{self.id} 还没有登记排班时段')
        return self.shift

    def order_key(self):
        """同一时段内谁先占用：本人先确认的先得，未确认的按受理先后。"""
        return (self.confirm_seq is None, self.confirm_seq or 0,
                self.accept_seq or 0, self.created_at, self.id)

    def to_dict(self):
        return {
            'id': self.id,
            'voucher': self.voucher,
            'requested': self.requested,
            'employer': self.employer,
            'roster': self.roster,
            'site': self.site,
            'role': self.role,
            'shift': list(self.shift) if self.shift is not None else None,
            'proof': self.proof,
            'described_as': self.described_as,
            'worker': self.worker,
            'status': self.status,
            'blocked_by': self.blocked_by,
            'started': self.started,
            'accept_seq': self.accept_seq,
            'confirm_seq': self.confirm_seq,
            'release_seq': self.release_seq,
            'created_at': self.created_at,
            'events': self.events,
        }

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise RuleError('处理记录应为对象')
        status = data.get('status')
        if status not in STATUS_LABELS:
            raise RuleError(f'保存的处理记录状态无效：{status}')
        shift = data.get('shift')
        if shift is not None:
            if not isinstance(shift, list) or len(shift) != 2:
                raise RuleError(f'保存的处理记录 {data.get("id")} 排班时段无效')
            shift = shift_window({'id': data.get('id'), 'shift': shift})
        try:
            return cls(
                id=data['id'], voucher=data['voucher'],
                requested=data.get('requested', data['voucher']),
                employer=data['employer'], roster=data.get('roster'),
                site=data.get('site'), role=data.get('role'), shift=shift,
                proof=data.get('proof'), described_as=data.get('described_as'),
                worker=data.get('worker'), status=status,
                blocked_by=data.get('blocked_by'),
                started=bool(data.get('started', status == 'active')),
                accept_seq=data.get('accept_seq'),
                confirm_seq=data.get('confirm_seq'),
                release_seq=data.get('release_seq'),
                created_at=data.get('created_at', 0),
                events=list(data.get('events', [])),
            )
        except KeyError as error:
            raise RuleError(f'保存的处理记录缺少字段 {error.args[0]}') from error


def load_workbook(path):
    """读取离线上也能接着办的工作簿；文件不存在时视为空工作簿。"""
    path = Path(path)
    if not path.exists():
        return {'hires': [], 'workers': {}, 'seq': 0}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise RuleError(f'无法读取工作簿 {path}：{error}') from error
    if not isinstance(data, dict):
        raise RuleError('工作簿应为对象')
    hires = data.get('hires')
    workers = data.get('workers')
    seq = data.get('seq')
    if not isinstance(hires, list) or not isinstance(workers, dict):
        raise RuleError('工作簿缺少处理记录或人员档案')
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise RuleError('工作簿的办理序号无效')
    for name, worker in workers.items():
        if not isinstance(name, str) or not isinstance(worker, dict):
            raise RuleError('工作簿中的人员档案无效')
        if worker.get('worker') != name:
            raise RuleError(f'人员档案 {name} 的编号不一致')
        if not isinstance(worker.get('hires'), list):
            raise RuleError(f'人员档案 {name} 缺少处理记录编号')
    return {'hires': hires, 'workers': workers, 'seq': seq}


def save_workbook(path, hires, workers, seq):
    """先写临时文件再替换，掉线或中断时不留下半份工作簿。"""
    path = Path(path)
    payload = {
        'seq': seq,
        'hires': [hire.to_dict() for hire in hires],
        'workers': workers,
    }
    tmp = path.with_name(f'.{path.name}.tmp')
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding='utf-8')
        tmp.replace(path)
    except OSError as error:
        raise RuleError(f'无法保存工作簿 {path}：{error}') from error
