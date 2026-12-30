import type { APIRoute } from "astro";
import { homeActivityData } from "../../lib/homeActivityData";
import { wisconsinToday } from "../../lib/today";
export const GET: APIRoute = () => new Response(JSON.stringify(homeActivityData(wisconsinToday())), {
  headers: { "Content-Type": "application/json" },
});
