/** Theme constants shared by the server layout and the client theme store (no "use client" here). */

export type PaletteId = "ice" | "aurora" | "ember" | "orchid" | "daylight";
export type LayoutId = "rail" | "top" | "compact";

export const PALETTE_IDS: PaletteId[] = ["ice", "aurora", "ember", "orchid", "daylight"];
export const LAYOUT_IDS: LayoutId[] = ["rail", "top", "compact"];
export const DEFAULT_PALETTE: PaletteId = "ice";
export const DEFAULT_LAYOUT: LayoutId = "rail";
export const THEME_STORAGE_KEY = "dashboard-theme-v1";

/** Runs before first paint so a saved theme never flashes the default. */
export const THEME_BOOT_SCRIPT = `(function(){try{var s=JSON.parse(localStorage.getItem(${JSON.stringify(THEME_STORAGE_KEY)})||"{}");var r=document.documentElement;if(${JSON.stringify(PALETTE_IDS)}.indexOf(s.palette)>-1)r.dataset.palette=s.palette;if(${JSON.stringify(LAYOUT_IDS)}.indexOf(s.layout)>-1)r.dataset.layout=s.layout;}catch(e){}})();`;
