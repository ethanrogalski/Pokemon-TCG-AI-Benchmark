"""Elo ratings from saved games. Every game is fitted at once (Bradley-Terry), so the order of the games does not matter."""
import math

import numpy as np

SCALE = 400 / math.log(10)  # Elo points per unit of log-odds
START, SPREAD = 1500, 350  # a prior on every rating, so a player who never lost stays finite


def name_of(player):
    """A model by its model ID, any other player by its name."""
    return player["model"] or player["player"]


def ratings(records):
    """One row per player, best first. Only finished games between two different players count; a draw is half a win each.

    `margin` is the 95% range around the rating. `better` is the chance that the player is truly stronger than the next row.
    """
    games = []
    for r in records:
        a, b = r["players"]
        if r["status"] == "finished" and name_of(a) != name_of(b):
            games.append((name_of(a), name_of(b), r["winner_seat"]))
    names = sorted({n for g in games for n in g[:2]})
    index = {n: k for k, n in enumerate(names)}
    size = len(names)
    if not size:
        return []
    score, wins, losses, draws = np.zeros((size, size)), np.zeros(size, int), np.zeros(size, int), np.zeros(size, int)
    for a, b, winner in games:
        i, j = index[a], index[b]
        if winner is None:
            score[i, j] += .5
            score[j, i] += .5
            draws[i] += 1
            draws[j] += 1
        else:
            win, lose = (i, j) if winner == 0 else (j, i)
            score[win, lose] += 1
            wins[win] += 1
            losses[lose] += 1
    played = score + score.T
    rating = np.full(size, float(START))
    for _ in range(100):
        p = 1 / (1 + np.exp(-(rating[:, None] - rating[None, :]) / SCALE))
        gradient = (score.sum(1) - (played * p).sum(1)) / SCALE - (rating - START) / SPREAD**2
        weight = played * p * (1 - p)
        hessian = (np.diag(weight.sum(1)) - weight) / SCALE**2 + np.eye(size) / SPREAD**2  # minus the second derivative
        step = np.clip(np.linalg.solve(hessian, gradient), -200, 200)
        rating += step
        if np.abs(step).max() < 1e-9:
            break
    p = 1 / (1 + np.exp(-(rating[:, None] - rating[None, :]) / SCALE))
    weight = played * p * (1 - p)
    covariance = np.linalg.inv((np.diag(weight.sum(1)) - weight) / SCALE**2 + np.eye(size) / SPREAD**2)
    # The ratings always average 1500, so only the distance from the field is uncertain, not where the whole field sits.
    around = np.eye(size) - 1 / size
    own = np.diag(around @ covariance @ around.T)
    order = np.argsort(-rating)
    rows = []
    for place, i in enumerate(order):
        better = None
        if place + 1 < size:
            j = order[place + 1]
            spread = math.sqrt(covariance[i, i] + covariance[j, j] - 2 * covariance[i, j])
            better = 0.5 * (1 + math.erf((rating[i] - rating[j]) / spread / math.sqrt(2)))
        rows.append({"name": names[i], "rating": float(rating[i]), "margin": 1.96 * math.sqrt(own[i]),
                     "wins": int(wins[i]), "losses": int(losses[i]), "draws": int(draws[i]),
                     "games": int(wins[i] + losses[i] + draws[i]), "better": better})
    return rows
