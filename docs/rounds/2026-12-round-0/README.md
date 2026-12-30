# Round 0: started, not finished

A trial of the ranked-round procedure with our own reference filters. **There are no results yet**, and there won't be any until every entry has flown and the seeds are revealed.

We stopped on 29 December 2026 for lack of time, with one of four entries flown. Nothing technical is in the way: nobody has run the rest.
The seeds stay secret so that it can still be finished.

- **Entries:** `loose_ekf`, `monitored_ekf`, `dead_reckoning` and `constant_velocity`, all ours. No outside team was invited, so this tests the referee, not anybody's filter.
- **Test:** 100 flights with a GPS signal that slowly drifts away, on secret seeds.
- **Commitment:** `0b3e44e2c6ca0ade35cd7ffb1345b692aa41e56eca02c9cfec6ada09b3e66ca1`, pushed on 29 December 2026 before any entry flew.

| Step | State |
|---|---|
| Commit to the seeds: [round.json](round.json) | done |
| Lock the entries: [entries.json](entries.json) | done, but published after `loose_ekf` had flown |
| Fly the entries | `loose_ekf` finished: [receipt](receipts/loose_ekf.sha256). `monitored_ekf` had flown about 80 flights when Docker was shut down; that attempt is thrown away and flown again from the start. The other two haven't flown |
| Reveal the seeds and the board | not done |

The operator, who holds the seeds, also wrote the entries. So this can't show independence, only that the procedure works. [How rounds work](../../rounds.md).
