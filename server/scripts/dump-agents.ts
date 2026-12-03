// Prints the /api/stocks and /api/follow payloads as JSON (debugging aid).
//   npx tsx scripts/dump-agents.ts > out.json
import { getFollowPayload, getStocksPayload } from "../src/services/stocksService.js";

process.stdout.write(JSON.stringify({ stocks: getStocksPayload(), follow: getFollowPayload() }));
process.exit(0);
