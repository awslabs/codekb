/**
 * ThemeSwitcher — the header control for choosing the colour mode.
 *
 * Like the language switcher, this builds a `menu-dropdown` descriptor for
 * `TopNavigation.utilities`. The stored preference (System default, Light or
 * Dark) is the single source of truth; see `hooks/useColorMode.ts`.
 */

import type { TopNavigationProps } from "@cloudscape-design/components/top-navigation";
import type { TFunction } from "i18next";

import { setColorModePreference } from "../hooks/useColorMode";
import { COLOR_MODE_PREFERENCES, type ColorModePreference } from "../theme/colorMode";

function isColorModePreference(id: string): id is ColorModePreference {
  return (COLOR_MODE_PREFERENCES as readonly string[]).includes(id);
}

/**
 * Build the `menu-dropdown` descriptor for the theme menu.
 *
 * @param t Translation function (labels resolve via the `nav.theme*` keys).
 * @param preference The saved preference, shown with a check mark.
 */
export function buildThemeUtility(
  t: TFunction,
  preference: ColorModePreference
): TopNavigationProps.MenuDropdownUtility {
  const labels: Record<ColorModePreference, string> = {
    system: t("nav.themeSystem"),
    light: t("nav.themeLight"),
    dark: t("nav.themeDark"),
  };

  return {
    type: "menu-dropdown",
    text: t("nav.theme"),
    iconName: "settings",
    ariaLabel: t("nav.themeAriaLabel"),
    items: COLOR_MODE_PREFERENCES.map((id) => ({
      id,
      text: labels[id],
      itemType: "checkbox" as const,
      checked: id === preference,
    })),
    onItemClick: (event) => {
      const selected = event.detail.id;
      // Validation boundary: only act on known preferences.
      if (isColorModePreference(selected)) {
        setColorModePreference(selected);
      }
    },
  };
}
