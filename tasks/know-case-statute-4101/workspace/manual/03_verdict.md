# 最终裁定口径
根据不动点收敛后 `approve` 与 `deny` 两个推导谓词的三值状态确定案件裁定：
- 若 `deny` 为 T，裁定为 `"deny"`；
- 否则若 `approve` 为 T 且 `deny` 为 F，裁定为 `"approve"`；
- 否则若 `approve` 为 U 或 `deny` 为 U，裁定为 `"escalate"`；
- 否则（两者均为 F），裁定为 `"defer"`。
