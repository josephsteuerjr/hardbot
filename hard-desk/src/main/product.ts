export type ProductId = "hard" | "soft" | "manager" | "analyst";
declare const __HARD_PRODUCT__: string;
declare const __HARD_TRANSITION_ORIGIN__: string;
const built = typeof __HARD_PRODUCT__ === "undefined" ? "" : __HARD_PRODUCT__;
export const PRODUCTS = {
  hard: { id: "hard", name: "Взыскание Хард", mode: "field", appId: "ru.rimborso.hard.field", dataName: "hard" },
  soft: { id: "soft", name: "Взыскание Софт", mode: "field", appId: "ru.rimborso.hard.soft", dataName: "soft" },
  manager: { id: "manager", name: "Взыскание СНГ — Руководитель", mode: "manager", appId: "ru.rimborso.hard.manager", dataName: "manager" },
  analyst: { id: "analyst", name: "Взыскание СНГ — Аналитик", mode: "analyst", appId: "ru.rimborso.hard.analyst", dataName: "analyst" },
} as const;
export const PRODUCT_ID = built in PRODUCTS ? built as ProductId : null;
// A QA build talks to a loopback feed and never opens the working profile.
export const FIXED_PRODUCT = PRODUCT_ID
  ? (__HARD_TRANSITION_ORIGIN__ ? { ...PRODUCTS[PRODUCT_ID], dataName: "transition-qa-" + PRODUCTS[PRODUCT_ID].id } : PRODUCTS[PRODUCT_ID])
  : null;
export const DEFAULT_SERVER = "https://hard.rimborso.ru";
export const RELEASE_URL = __HARD_TRANSITION_ORIGIN__ ? __HARD_TRANSITION_ORIGIN__ + "/feed/" :
  "https://github.com/josephsteuerjr/hard-desktop-releases/releases/latest/download/";
// A QA build keeps its downloaded updates apart from the working application's.
export const UPDATER_CACHE_NAME: string | null = __HARD_TRANSITION_ORIGIN__ ? "hard-" + PRODUCT_ID + "-transition-qa" : null;
