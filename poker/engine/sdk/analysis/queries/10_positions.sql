-- Your hands and net by position at the table (BTN is the button; SB and BB the blinds).
SELECT position, count(*) AS hands, round(sum(net_bb), 2) AS net_bb,
       round(100.0 * sum(net_bb) / count(*), 1) AS bb_per_100
FROM you
GROUP BY position
ORDER BY instr('BTN SB  BB  UTG HJ  CO  ', position);
