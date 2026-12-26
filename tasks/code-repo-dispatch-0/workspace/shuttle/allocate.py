from .cost import candidates, distance


def assign(jobs, stations, fixed):
    rows = []
    for job in jobs:
        options = candidates(job, stations)
        if not options:
            rows.append([job[0], None])
            continue
        s = min(options, key=lambda x: distance(job, x))
        s[3] -= 1
        rows.append([job[0], s[0]])
    return sorted(rows)
