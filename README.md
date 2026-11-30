# 季节用工凭条核验与首班权限开通

`records/` 中的资料供线下核对。人员、地点、设备和材料均为合成代号。每份 JSON 是对象数组，`id` 在文件内唯一。时间使用同一业务时钟的相对分钟。班次、证明或任命的结束时刻不计入有效时段。资料中没有标注结束时间的任职或限期表示尚未登记结束。

- `vouchers.json` 存放劳务站凭条编号、归属和替换关系。
- `proofs.json` 存放现场身份核验结果。
- `roster.json` 存放各单位聘用与班次申请。

采用 Python 3.11.2 标准库。可以在项目目录运行：

```sh
python3 -m unittest -v
python3 inspect_records.py
```

查看单个来源可用 `--source`，切换一组资料目录可用 `--directory`。这个入口仅核对已经提供的记录编号。

## 报到与首次上岗办理

`onboarding` 包把凭条、现场核验和名册合成一套可以实际办理的流程；办理结果
保存在一个工作簿文件里，现场掉线后重新装载即可接着办。所有判断都按同一业务
时钟的相对分钟进行。

### 规则

- **一人一档。** 现场核验（`identify`）把该次核验覆盖的凭条关联到同一位员工。
  两张分属不同单位、姓名又能对上的凭条，可以在一次核验里关联到同一个人；
  但在他同意对应单位之前，各单位只能查本单位的报到处理进度，另一单位的合同
  或证明不对外开放。
- **同名不等于同一人。** 只有姓名提示、没有现场核验依据的凭条不建立处理记录，
  查回空结果，留待处理；有核验依据的才按核验结论关联到人。
- **补发后旧号失效。** 凭条沿 `replaced_by` 解析到当前号；旧号再次提交只能查回
  原处理结果与当前排班进度，不能据以新开通报到。递交新号才会新建记录。
- **按改期链末端办理。** 名册里的 `amends` 表示改期；报到一律使用改期链末端
  的时段，避免按已经改掉的旧班占位。
- **一份凭条一条记录。** 同一单位对同一张凭条只保留一条处理记录，重复递交返回
  同一条；两家单位各自保留自己的记录，互不覆盖。
- **先确认先得。** 一个人在同一时段只能有一份占用现场签到资格的排班。本人确认
  第一份排班后，第二份即使核验通过也停在“待排班”，直到原单位释放或改期、或
  第二份自己改期到位，才轮到本人确认并开通新班。改期或释放都会让排队者按先后
  重新计算。班次是半开区间，结束时刻不计入有效时段。

### 工作台状态

| 状态 | 含义 |
| --- | --- |
| `pending_verification` | 待确认身份：记录已收下，现场核验尚未关联到本人 |
| `ready` | 待本人确认：已核验、时段无冲突，等本人确认排班 |
| `waiting` | 待排班：时段被更早确认的排班占用，等改期或原单位释放 |
| `confirmed` | 待上岗：本人已确认，尚未开通首班 |
| `active` | 在岗：首班权限已开通 |
| `released` | 已释放：原单位交回时段，不再占用 |

`workstation(employer)` 把 `pending_verification` 与 `waiting` 分开返回，不会把
“身份还没确认”和“排班还没轮到”混在一起。

### 使用示例

```python
from onboarding import OnboardingService, RuleError

service = OnboardingService('records', workbook='workbook.json')

# 现场核验：一次关联两张凭条到同一员工，只建一个个人档案
service.identify('visit-3', at=12)

# 凭条报到；重复递交（含旧号）返回原记录
east, created = service.intake('east-5', at=12, proof_id='visit-3')
west, _ = service.intake('west-new', at=13, proof_id='visit-3',
                         roster_id='west-a')

# 把两份排到同一时段，演示先确认先得
east = service.reschedule(east.id, 50, 70, at=14)

# 本人确认先上 east；west 随即停在待排班，等 east 改期或释放
service.confirm(east.id, at=15, worker='worker-16')
service.workstation('west')['waiting']   # [west]

# 原单位释放后，排队者回到待本人确认
service.release(east.id, at=20)
service.confirm(west.id, at=21, worker='worker-16')

# 开通首班；同一时段第二份会被拒绝
service.start(west.id, at=22, worker='worker-16')

# 查回凭条的处理结果与当前进度（旧号也能查回原记录）
service.lookup('west-old', employer='west')
service.workstation('east')
```

`RuleError` 表示请求违反规则、业务未受理（例如旧号开通、同一时段重复开通、凭条
不在核验结论中）。`DecisionError` 是其子类，表示请求可以受理但资料本身有歧义
（例如同一张凭条对应多份有效班次），需要现场确认后才能继续。

## 现场操作顺序

1. 凭条先收下也可以：`intake(voucher, at)` 不传核验时会停在 `pending_verification`，
   工作台的待确认身份区能看到它。
2. 核验到位后 `identify(proof, at)` 把它关联到个人档案；同一份核验可以把两张
   凭条并到同一个 `worker`，不会新建第二个档案。
3. 两家单位各自 `intake`；此时只要没人确认，两份都显示 `ready`，可以先后递班。
4. 本人在工作台 `confirm` 第一份后，另一份自动转为 `waiting`，进度说明会指出
   在等哪家单位的哪条记录。
5. 原单位 `release`，或任一方 `reschedule` 让出时段，排队者回到 `ready`；
   本人再 `confirm`、单位再 `start`。
6. 每一步都会写入工作簿；重新打开 `OnboardingService` 会从工作簿恢复状态与
   每张凭条各自的事件记录。
