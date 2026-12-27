# Previous-edition notes (written before building, 27 Dec 2026)

No earlier predictions-week edition exists to study, so these notes come
from this entrant's verified predicted.gg races of 22–23 Dec 2026 and
RULES.txt; no leaderboard data is invented. Crypto-race-02 paid $1.40 and
stocks-race-01 paid $2.00, while crypto-race-01 finished rank 35/1,101 and
was not paid. MPPM at gamma=10 over daily UTC splits punishes variance
roughly five times harder than it rewards mean return, so this bot buys
only high-probability favorites in small diversified sizes, banks a small
daily gain and then sits flat, and treats a flat day (exactly par) as
better than forcing a trade. The old bots also died on unretried HTTP
errors and VM restarts, so every call here retries with backoff, ambiguous
orders are reconciled against the server order list before any retry, and
state plus the order counter persist atomically.
