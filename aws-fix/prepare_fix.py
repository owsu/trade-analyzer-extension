from pathlib import Path

path = Path(__file__).parent / 'database.py'
text = path.read_text()
start = text.index('            # Recompute a bounded cohort.')
end = text.index('            admitted_users: set[int] = set()', start)
section = text[start:end]
query_start = section.index('            candidates = connection.execute(')
resets = section[:query_start]
candidate_query = section[query_start:]
asset_start = text.index('            active_assets = connection.execute(', end)
asset_end = text.index('            for asset in active_assets:', asset_start)
asset_query = text[asset_start:asset_end]
asset_query = asset_query.replace(
    'FROM rolimons_trade_ad_items i\n                JOIN rolimons_trade_ads a ON a.ad_id=i.ad_id',
    'FROM rolimons_trade_ads a\n                CROSS JOIN rolimons_trade_ad_items i ON i.ad_id=a.ad_id')
text = text[:asset_start] + text[asset_end:]
text = text[:start] + (
    '            connection.commit()\n\n'
    '            # Aggregate in autocommit mode so other collectors can write.\n'
    '            # Ad persistence and cohort publication are separate atomic steps.\n'
    + candidate_query + asset_query + '\n'
    '            connection.execute("BEGIN IMMEDIATE")\n' + resets
) + text[end:]
path.write_text(text)

path = Path(__file__).parent / 'scripts/infer_trades.py'
text = path.read_text().replace('import json\n', 'import json\nimport sqlite3\n')
text = text.replace('    while True:\n        print(json.dumps(run_cycle(database), indent=2))', '''    while True:
        for attempt in range(3):
            try:
                result = run_cycle(database)
                print(json.dumps(result, indent=2), flush=True)
                break
            except sqlite3.OperationalError as exc:
                # Retry only contention; schema, disk and other failures must surface.
                code = getattr(exc, "sqlite_errorcode", 0) or 0
                if code & 0xFF not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if args.once and attempt == 2:
                    raise
                delay = min(5 * (2 ** attempt), 20)
                print(json.dumps({"error": str(exc), "retry_after_seconds": delay}), flush=True)
                time.sleep(delay)''')
path.write_text(text)
