本版替代第一版的可见性和排序两条，其余继承。将 published 上限改为每笔 asof（含该日），允许追溯。
依次优先取 rank 大、site 精确、product 精确、published 晚、id 字典序小的规则。仅返回该条的 action 和 id。