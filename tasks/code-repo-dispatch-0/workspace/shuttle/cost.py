def distance(job, station):
    return abs(job[3] - station[2])


def candidates(job, stations):
    return [s for s in stations if s[3] and job[2] in s[1]]
