def run_with_retry(fn, max_retries=0):
    attempts = 0
    last_err = None
    while attempts < max(1, max_retries):
        attempts += 1
        try:
            return fn(), attempts
        except Exception as ex:
            last_err = ex
    raise last_err
