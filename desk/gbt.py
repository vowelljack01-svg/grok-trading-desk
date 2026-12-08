"""Small gradient-boosted decision trees for binary targets, pure python (no numpy on the deploy image).

Histogram trees (quantile bins per feature), logloss, depth-limited, L2 on leaf values, min rows per leaf, histogram
subtraction for the larger child. ~150 depth-3 trees on 10k rows x 31 features train in well under a minute in a child
process (desk/convrun.py runs the fit with multiprocessing 'spawn' so the scan / mark threads never wait on the GIL).
The model is plain JSON-able lists: trees are nested [feature, threshold, left, right] nodes, leaves are floats."""
import math

DEFAULTS = {"n_trees": 150, "depth": 3, "lr": 0.05, "min_leaf": 80, "l2": 1.0, "bins": 32}


def _sig(z):
    return 1 / (1 + math.exp(-max(min(z, 30), -30)))


def _edges(vals, nb):
    s = sorted(vals)
    n = len(s)
    out = []
    for k in range(1, nb):
        v = s[min(n - 1, k * n // nb)]
        if not out or v > out[-1]:
            out.append(v)
    if out and out[-1] >= s[-1]:
        out.pop()
    return out   # bin b holds values in (edges[b-1], edges[b]]; x <= edges[b] goes to bins <= b


def _bin(v, edges):
    lo, hi = 0, len(edges)
    while lo < hi:   # first edge >= v
        mid = (lo + hi) // 2
        if edges[mid] < v:
            lo = mid + 1
        else:
            hi = mid
    return lo


def fit(X, y, **kw):
    """X: list of rows (lists of floats), y: 0/1. Returns {"init", "lr", "trees", "gain", "n"}."""
    c = {**DEFAULTS, **kw}
    n, k = len(X), len(X[0])
    lam, ml, lr = float(c["l2"]), int(c["min_leaf"]), float(c["lr"])
    edges = [_edges([r[j] for r in X], c["bins"]) for j in range(k)]
    cols = [[_bin(r[j], edges[j]) for r in X] for j in range(k)]
    nbs = [len(e) + 1 for e in edges]
    pbar = min(max(sum(y) / n, 1e-4), 1 - 1e-4)
    init = math.log(pbar / (1 - pbar))
    F = [init] * n
    trees, gain = [], [0.0] * k

    def hist(rows, g, h):
        out = []
        for j in range(k):
            col, nb = cols[j], nbs[j]
            G, H, C = [0.0] * nb, [0.0] * nb, [0] * nb
            for i in rows:
                b = col[i]
                G[b] += g[i]
                H[b] += h[i]
                C[b] += 1
            out.append((G, H, C))
        return out

    def best(hs, Gt, Ht, Ct):
        bj, bb, bg = -1, -1, 0.0
        base = Gt * Gt / (Ht + lam)
        for j in range(k):
            G, H, C = hs[j]
            gl = hl = 0.0
            cl = 0
            for b in range(nbs[j] - 1):
                gl += G[b]
                hl += H[b]
                cl += C[b]
                if cl < ml:
                    continue
                if Ct - cl < ml:
                    break
                gr, hr = Gt - gl, Ht - hl
                gn = gl * gl / (hl + lam) + gr * gr / (hr + lam) - base
                if gn > bg:
                    bj, bb, bg = j, b, gn
        return bj, bb, bg

    def build(rows, hs, g, h, d):
        Gt = sum(g[i] for i in rows)
        Ht = sum(h[i] for i in rows)
        if d >= c["depth"] or len(rows) < 2 * ml:
            return -Gt / (Ht + lam) * lr, rows
        j, b, gn = best(hs, Gt, Ht, len(rows))
        if j < 0:
            return -Gt / (Ht + lam) * lr, rows
        gain[j] += gn
        col = cols[j]
        L = [i for i in rows if col[i] <= b]
        R = [i for i in rows if col[i] > b]
        small, big = (L, R) if len(L) <= len(R) else (R, L)
        hs_s = hist(small, g, h)
        hs_b = [([a - s_ for a, s_ in zip(P[0], S[0])], [a - s_ for a, s_ in zip(P[1], S[1])], [a - s_ for a, s_ in zip(P[2], S[2])])
                for P, S in zip(hs, hs_s)]
        hl, hr = (hs_s, hs_b) if small is L else (hs_b, hs_s)
        lt, ll = build(L, hl, g, h, d + 1)
        rt, rl = build(R, hr, g, h, d + 1)
        return [j, edges[j][b], lt, rt], None

    allrows = list(range(n))
    for _ in range(int(c["n_trees"])):
        p = [_sig(f) for f in F]
        g = [pi - yi for pi, yi in zip(p, y)]
        h = [max(pi * (1 - pi), 1e-6) for pi in p]
        tree, _ = build(allrows, hist(allrows, g, h), g, h, 0)
        trees.append(tree)
        for i in range(n):
            F[i] += _walk(tree, X[i])
    return {"init": init, "trees": trees, "gain": gain, "n": n, "params": c}


def _walk(node, x):
    while isinstance(node, list):
        node = node[2] if x[node[0]] <= node[1] else node[3]
    return node


def predict(m, x):
    return _sig(m["init"] + sum(_walk(t, x) for t in m["trees"]))


def importance(m, names):
    """Share of total split gain per feature (sums to 1)."""
    tot = sum(m["gain"]) or 1.0
    return {n: round(g / tot, 4) for n, g in zip(names, m["gain"])}
