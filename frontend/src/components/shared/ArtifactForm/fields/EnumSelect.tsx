import { useTranslation } from "react-i18next";

import {
  enumDomainForAttribute,
  enumLabelOrNull,
  normalizeEnumValue,
  optionText,
  type EnumDomain,
} from "../../../../utils/enumLabels";
import styles from "../ArtifactForm.module.css";
import {
  FieldShell,
  ariaProps,
  isEffectiveRequired,
  type FieldProps,
} from "./FieldShell";

export function EnumSelect({
  attribute,
  value,
  onChange,
  disabled,
  errors,
  invalid,
  testId,
}: FieldProps<string | null>): JSX.Element {
  const { i18n, t } = useTranslation();
  // #2116: `Requirement.level` arrives as a JSON number (`1`) while the
  // definition's option values are strings (`"1"`), so `===` called it unknown
  // and the control rendered "Unbekannter Wert: 1" for a perfectly valid value.
  const raw = normalizeEnumValue(value) ?? "";
  // #2116: an attribute that belongs to a registered enum domain renders the
  // translated label from `utils/enumLabels.ts`, not the definition-supplied
  // option label — the definitions copy one English `choices` label into both
  // the `de` and the `en` slot ("Derived from hierarchy" in a German form).
  const domain: EnumDomain | null = enumDomainForAttribute(attribute.name);
  /**
   * The registered domain is matched case-insensitively, so a legacy
   * `category: "Functional"` binds to the canonical `functional` option. The
   * select then shows ONE option instead of the value plus a duplicate
   * anti-downgrade entry — nothing is written, so the stored value is only
   * canonicalised if the user actually changes something.
   */
  const canonical = domain
    ? attribute.options.find(
        (option) => option.value.toLowerCase() === raw.toLowerCase()
      )?.value
    : attribute.options.find((option) => option.value === raw)?.value;
  const current = canonical ?? raw;
  // Issue #274: a <select> silently displays option[0] when its value matches
  // no option, so a Save would downgrade a legacy value the user never
  // touched. Keep the unknown value as a real option instead.
  const isUnknown = current !== "" && canonical === undefined;
  return (
    <FieldShell
      attribute={attribute}
      language={i18n.language}
      errors={errors}
      testId={testId}
    >
      <select
        id={testId}
        data-testid={testId}
        className={`${styles.control} ${errors?.length ? styles.controlInvalid : ""}`}
        required={isEffectiveRequired(attribute)}
        value={current}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value || null)}
        {...ariaProps(attribute, testId, errors, { invalid })}
      >
        {!attribute.required ? <option value="">{t("artifactForm.noneOption")}</option> : null}
        {isUnknown ? (
          <option value={current}>
            {/* A registered domain resolves the label here; anything else keeps
                the #274 anti-downgrade marker so a legacy value stays visible
                and selectable. */}
            {(domain ? enumLabelOrNull(t, domain, current) : null) ??
              t("artifactForm.unknownValue", { value: current })}
          </option>
        ) : null}
        {attribute.options.map((option) => (
          <option key={option.value} value={option.value}>
            {/* One shared resolver (#2116): registry -> definition label ->
                raw. `enumLabelOrNull`, not `enumLabel`: an attribute NAME can
                be shared by two vocabularies (`category` is the Requirement's
                functional/… list and the Issue's defect/… list), so a registry
                miss must fall back silently to the definition's own label. */}
            {optionText(t, attribute.name, option, i18n.language)}
          </option>
        ))}
      </select>
    </FieldShell>
  );
}
