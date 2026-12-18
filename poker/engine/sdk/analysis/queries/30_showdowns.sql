-- Each opponent by name: the showdowns you both reached, and your net in them.
SELECT o.name AS opponent, count(*) AS showdowns, round(sum(y.net_bb), 2) AS your_net_bb
FROM you y
JOIN seats o ON o.table_no = y.table_no AND o.hand = y.hand AND o.chair != y.chair
WHERE y.showdown = 1 AND y.folded = 0 AND o.folded = 0
GROUP BY o.name
ORDER BY showdowns DESC, opponent;
