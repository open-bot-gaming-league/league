-- Where your hands ended: the street you folded on, won with everyone else folded, or at a showdown.
WITH ended AS (
  SELECT y.net_bb,
         CASE WHEN f.street IS NOT NULL THEN 'fold_' || f.street
              WHEN y.showdown = 1 THEN 'showdown'
              ELSE 'uncontested' END AS ending
  FROM you y
  LEFT JOIN actions f ON f.table_no = y.table_no AND f.hand = y.hand AND f.chair = y.chair AND f.kind = 'fold'
)
SELECT ending, count(*) AS hands, round(sum(net_bb), 2) AS net_bb
FROM ended
GROUP BY ending
ORDER BY instr('fold_preflop fold_flop fold_turn fold_river uncontested showdown', ending);
