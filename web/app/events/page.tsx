import { redirect } from "next/navigation";

// Events are listed on the Live Trade page; only single events have their own page.
export default function EventsIndexPage() {
  redirect("/live-trade");
}
