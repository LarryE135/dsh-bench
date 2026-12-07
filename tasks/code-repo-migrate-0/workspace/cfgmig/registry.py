class StepRegistry:
    def __init__(self):
        self._steps = {}

    def register(self, src_ver, dst_ver, fn):
        self._steps[src_ver] = (dst_ver, fn)

    def next_step(self, ver):
        return self._steps.get(ver)
