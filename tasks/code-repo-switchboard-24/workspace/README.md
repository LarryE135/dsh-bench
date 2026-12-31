# 河港对账台三期
入口 gateway.replay(initial, capacity, events) 每次调用是一台全新网关。返回数组，每个事件依次贡献一行数组。只考虑合法输入，每次至多 4000 个事件，容量 0 至 48。操作名、店、单、用户、语言、票均为字符串，版号、金额和容量为整数。
沿用 clients/ 下的第二版接口和 service/ 交接。新增的路由变更单优先，archive/ 为已下线版本。另读维修组说明，交付 gateway.probes()。
