-- Your five biggest wins and five biggest losses, with your cards and the board.
SELECT * FROM (SELECT table_no, hand, position, cards, board, round(net_bb, 2) AS net_bb FROM you ORDER BY net DESC, table_no, hand LIMIT 5)
UNION ALL
SELECT * FROM (SELECT table_no, hand, position, cards, board, round(net_bb, 2) AS net_bb FROM you ORDER BY net ASC, table_no, hand LIMIT 5);
