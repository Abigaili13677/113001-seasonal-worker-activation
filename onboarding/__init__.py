"""报到核验与首班权限开通。

凭条由劳务站发放，人员身份必须经现场核验（proof）才能确认；每个自然人只保留
一个个人档案（worker），各单位的聘用、地块与岗位许可仍由各单位自行确认。
"""
from .store import RuleError, DecisionError, Store
from .vouchers import StaffCard
from .hire import Hire, STATUS_LABELS
from .shift import ShiftService
from .service import OnboardingService

__all__ = [
    'RuleError', 'DecisionError', 'Store', 'StaffCard', 'Hire',
    'STATUS_LABELS', 'ShiftService', 'OnboardingService',
]
