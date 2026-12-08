# P131 preview close diagnostics

Observed on b31: the Mini App opened Entrance twice, then the second close left HA camera unavailable. HA logged seen=2, rejected=1, queued=1, flushed=1 and an unconfirmed RELEASE. None of the four response classification flags was set.

This candidate changes diagnostics only. The new warning gives masks before and after the RELEASE write, scoped to the current process and preview generation. Bit 1 means an unexpected peer sequence, bit 2 an acknowledgement one step behind, bit 4 another acknowledgement mismatch. The same frame can set more than one bit. No raw fields or packet content are logged.

Both pinned offline native builds matched. The existing reservation and terminal proof remain required. Before a live run identify a supported recovery for the unresolved b31 session or obtain independent release evidence. Then open and close Entrance twice via the Mini App. Validate both closures, video at each open and admission after each close. Stop on failure. No Ring is needed.
