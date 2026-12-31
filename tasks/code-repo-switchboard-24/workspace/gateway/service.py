from .views import Shelf, view


def replay(initial, capacity, events):
    db = {(shop, item): [1, amount] for shop, item, amount in initial}
    cache = Shelf(capacity)
    tickets, loading = {}, {}
    serial = 0
    out = []
    for op, *args in events:
        if op == "open":
            ticket, shop, item, user, lang = args
            key = view(shop, item, user, lang)
            if key in cache:
                row = ["hit", 0]
                value = cache[key]
            else:
                if key in loading:
                    row = ["join", loading[key]]
                else:
                    serial += 1
                    loading[key] = serial
                    row = ["load", serial]
                value = db.get((shop, item), [0, None])
            tickets[ticket] = key, value
        elif op in ("finish", "cancel"):
            key, value = tickets.pop(args[0])
            loading.pop(key, None)
            if op == "finish":
                cache.store(key, value)
                row = value
            else:
                row = ["cancelled"]
        else:
            shop, item = args[:2]
            current = db.get((shop, item), [0, None])[0]
            if op == "drop":
                row = ["dropped"]
            elif args[2] == current:
                db[shop, item] = [current + 1, args[3]]
                row = ["ok", current + 1]
            else:
                row = ["reject", current]
            cache.clear()
        out.append(row)
    return out


def probes():
    return "[]"
