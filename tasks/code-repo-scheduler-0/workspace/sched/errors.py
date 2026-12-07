class SchedulerError(Exception):
    pass

class CycleError(SchedulerError):
    pass

class FatalTaskError(SchedulerError):
    pass
