from kvcache import CacheService, ManualClock

def test_basic_set_get():
    c = CacheService(capacity=4, clock=ManualClock())
    c.set('app:a', 1)
    assert c.get('app:a') == 1
