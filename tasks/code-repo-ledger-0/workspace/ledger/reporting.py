def trial_balance(engine):
    accounts = sorted({acc for e in engine.store.all_entries() for acc, _, _ in e.base_lines})
    return {acc: engine.account_balance(acc) for acc in accounts}
