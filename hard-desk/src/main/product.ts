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
export const FIXED_PRODUCT = PRODUCT_ID ? PRODUCTS[PRODUCT_ID] : null;
export const DEFAULT_SERVER = "https://hard.rimborso.ru";
export const RELEASE_URL = __HARD_TRANSITION_ORIGIN__ ? __HARD_TRANSITION_ORIGIN__ + "/feed/" :
  "https://github.com/josephsteuerjr/hard-desktop-releases/releases/latest/download/";
