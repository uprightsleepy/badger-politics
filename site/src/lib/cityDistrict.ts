/** The reader's saved city-council district, for addresses inside a
 * covered city (Milwaukee, West Allis). Device-only, same as the state
 * districts; this module owns the key. */
import { cityDistrictAt } from "./lookup.ts";
import { store } from "./store.ts";

export type CityDistrict = { t: string; d: number };

const KEY = "bp-city-district";

export const savedCityDistrict = (): CityDistrict | null => {
  try {
    const raw = store.get(KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const d = Number(parsed?.d);
    if (typeof parsed?.t !== "string" || !Number.isInteger(d) || d < 1 || d > 15) {
      throw new Error("saved city district out of range");
    }
    return { t: parsed.t, d };
  } catch {
    store.remove(KEY);
    return null;
  }
};

export const saveCityDistrict = (c: CityDistrict): void => {
  store.set(KEY, JSON.stringify(c));
};

export const forgetCityDistrict = (): void => {
  store.remove(KEY);
};

export const resolveCity = async (lng: number, lat: number): Promise<CityDistrict | null> => {
  const hit = await cityDistrictAt(lng, lat).catch(() => null);
  if (hit) saveCityDistrict({ t: hit.tenant, d: hit.district });
  else forgetCityDistrict();
  return hit ? { t: hit.tenant, d: hit.district } : null;
};
