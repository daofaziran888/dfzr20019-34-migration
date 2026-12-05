from pydantic import BaseModel, ConfigDict, Field


class Intake(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class SensorInput(Intake):
    '传感器注册由负责人核对测量类型与采样频率后，执行注册传感器。'
    field_1: str = Field(
        alias='传感器编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='安装桥段',
        min_length=1,
    )
    field_3: str = Field(
        alias='测量类型',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='采样频率',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )
    field_9: str | None = Field(
        alias='时区',
        default=None,
        description='设备/网关所属 IANA 时区，如 Asia/Shanghai；旧版无时区采集时刻按此时区还原',
    )


class BridgeSegInput(Intake):
    '桥梁分段由负责人核对起点桩号与结构类型后，执行登记桥段。'
    field_1: str = Field(
        alias='段号',
        min_length=1,
    )
    field_2: str = Field(
        alias='起点桩号',
        min_length=1,
    )
    field_3: str = Field(
        alias='终点桩号',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='结构类型',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class RawReadingInput(Intake):
    '原始读数由负责人核对传感器编号与数值后，执行持久化读数。'
    field_1: str = Field(
        alias='传感器编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='采集时刻',
        min_length=1,
    )
    field_3: str = Field(
        alias='数值',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='单位',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class AggBatchInput(Intake):
    '归集批次由负责人核对时间窗口与采读数后，执行生成批次。'
    field_1: str = Field(
        alias='覆盖桥段',
        min_length=1,
    )
    field_2: str = Field(
        alias='时间窗口',
        min_length=1,
    )
    field_3: str = Field(
        alias='采读数',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='批次状态',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class AnomalyDetectInput(Intake):
    '异常检测由负责人核对异常类型与偏离阈值后，执行标记异常。'
    field_1: str = Field(
        alias='批次编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='异常类型',
        min_length=1,
    )
    field_3: str = Field(
        alias='偏离阈值',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='发生时段',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class PushTargetInput(Intake):
    '推送目标由负责人核对接口地址与数据格式后，执行登记目标。'
    field_1: str = Field(
        alias='平台名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='接口地址',
        min_length=1,
    )
    field_3: str = Field(
        alias='数据格式',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='鉴权方式',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class DeliveryInput(Intake):
    '投递任务由负责人核对推送状态与投递时刻后，执行发起投递。'
    field_1: str = Field(
        alias='目标平台',
        min_length=1,
    )
    field_2: str = Field(
        alias='批次编号',
        min_length=1,
    )
    field_3: str = Field(
        alias='推送状态',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='投递时刻',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class RetryQueueInput(Intake):
    '重试队列由负责人核对失败原因与已重试次数后，执行加入重试。'
    field_1: str = Field(
        alias='原投递编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='失败原因',
        min_length=1,
    )
    field_3: str = Field(
        alias='已重试次数',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='下次重试',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class FilterRuleInput(Intake):
    '过滤规则由负责人核对筛选条件与处理动作后，执行启用规则。'
    field_1: str = Field(
        alias='规则名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='适用桥段',
        min_length=1,
    )
    field_3: str = Field(
        alias='筛选条件',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='处理动作',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class CalibrationInput(Intake):
    '校准记录由负责人核对校准方法与系数后，执行登记校准。'
    field_1: str = Field(
        alias='传感器编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='校准方法',
        min_length=1,
    )
    field_3: str = Field(
        alias='校准系数',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='校准日期',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class QualityFlagInput(Intake):
    '数据标记由负责人核对标记类型与标记理由后，执行添加标记。'
    field_1: str = Field(
        alias='原始读数编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='标记类型',
        min_length=1,
    )
    field_3: str = Field(
        alias='标记理由',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='标记人',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class TransformInput(Intake):
    '数据转换由负责人核对输入格式与输出格式后，执行启用转换。'
    field_1: str = Field(
        alias='规则名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='输入格式',
        min_length=1,
    )
    field_3: str = Field(
        alias='输出格式',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='转换脚本',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class ScadaLinkInput(Intake):
    'SCADA链路由负责人核对通讯协议与心跳间隔后，执行激活链路。'
    field_1: str = Field(
        alias='链路名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='远端地址',
        min_length=1,
    )
    field_3: str = Field(
        alias='通讯协议',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='心跳间隔',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class ThresholdCfgInput(Intake):
    '阈值配置由负责人核对位移上限与频率上限后，执行启用方案。'
    field_1: str = Field(
        alias='方案名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='适用桥段',
        min_length=1,
    )
    field_3: str = Field(
        alias='位移上限',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='频率上限',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class PeriodicInput(Intake):
    '周期采集由负责人核对采集间隔与起止时段后，执行启动计划。'
    field_1: str = Field(
        alias='计划名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='传感器列表',
        min_length=1,
    )
    field_3: str = Field(
        alias='采集间隔',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='起止时段',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class EventLogInput(Intake):
    '事件日志由负责人核对事件类型与涉及链路后，执行归档事件。'
    field_1: str = Field(
        alias='事件类型',
        min_length=1,
    )
    field_2: str = Field(
        alias='涉及链路',
        min_length=1,
    )
    field_3: str = Field(
        alias='事件描述',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='记录时刻',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class DispatchLeaseInput(Intake):
    '处理租约由负责人核对领取方与租约到期后，执行确认完成。'
    field_1: str = Field(
        alias='批次编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='领取方',
        min_length=1,
    )
    field_3: str = Field(
        alias='租约到期',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='完成标识',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class StatsInput(Intake):
    '运行统计由负责人核对投递成功率与异常批数后，执行生成快照。'
    field_1: str = Field(
        alias='统计时段',
        min_length=1,
    )
    field_2: str = Field(
        alias='接收读数',
        min_length=1,
    )
    field_3: str = Field(
        alias='异常批数',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='投递成功率',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


PAYLOADS = {
    'sensor': SensorInput,
    'bridge_seg': BridgeSegInput,
    'raw_reading': RawReadingInput,
    'agg_batch': AggBatchInput,
    'anomaly_detect': AnomalyDetectInput,
    'push_target': PushTargetInput,
    'delivery': DeliveryInput,
    'retry_queue': RetryQueueInput,
    'filter_rule': FilterRuleInput,
    'calibration': CalibrationInput,
    'quality_flag': QualityFlagInput,
    'transform': TransformInput,
    'scada_link': ScadaLinkInput,
    'threshold_cfg': ThresholdCfgInput,
    'periodic': PeriodicInput,
    'event_log': EventLogInput,
    'dispatch_lease': DispatchLeaseInput,
    'stats': StatsInput,
}
