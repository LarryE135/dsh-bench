def migrate(old):
    return {
        "v": 2,
        "balance": old["wallet"].copy(),
        "seen": {},
        "holds": {},
        "queue": [],
        "next": 1,
    }
