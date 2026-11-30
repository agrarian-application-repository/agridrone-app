"""Field geometry: distances, the closed TSP tour a mission flies, and the area it covers."""
import math


def haversine(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres."""
    dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return 6371000 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def solve_tsp(points, k='latitude', l='longitude'):
    """Closed tour home -> every sensor -> home (the UAV ends with RTL): nearest neighbour, then 2-opt.

    points[0] is the start/home and stays first. Returns (ordered points, tour length in km).
    """
    n = len(points)
    if n < 2:
        return points[:], 0.0
    d = [[haversine(a[k], a[l], b[k], b[l]) for b in points] for a in points]
    order, todo = [0], set(range(1, n))
    while todo:
        nxt = min(todo, key=lambda j: d[order[-1]][j])
        order.append(nxt)
        todo.remove(nxt)
    improved = True
    while improved:
        improved = False
        for i in range(1, n - 1):
            for j in range(i + 1, n):
                a, b, c, e = order[i - 1], order[i], order[j], order[(j + 1) % n]
                if d[a][c] + d[b][e] < d[a][b] + d[c][e] - 1e-9:
                    order[i:j + 1] = reversed(order[i:j + 1])
                    improved = True
    length = sum(d[order[i]][order[(i + 1) % n]] for i in range(n))
    return [points[i] for i in order], round(length / 1000, 2)


def coverage_area_ha(coords):
    """Area of the convex hull around (lat, lon) points, in hectares."""
    if len(coords) < 3:
        return 0.0
    lat0 = sum(c[0] for c in coords) / len(coords)
    pts = sorted({(lon * 111320 * math.cos(math.radians(lat0)), lat * 110540) for lat, lon in coords})

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    hull = []
    for seq in (pts, pts[::-1]):  # Andrew's monotone chain
        part = []
        for p in seq:
            while len(part) >= 2 and cross(part[-2], part[-1], p) <= 0:
                part.pop()
            part.append(p)
        hull += part[:-1]
    area = sum(hull[i][0] * hull[i - 1][1] - hull[i - 1][0] * hull[i][1] for i in range(len(hull)))
    return round(abs(area) / 2 / 10000, 2)
