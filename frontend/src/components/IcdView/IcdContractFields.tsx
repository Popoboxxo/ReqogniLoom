/**
 * IcdContractFields — the six-field interface-contract block of the ICD forms.
 *
 * leaf_id: COMP-RF-001 (IcdView)
 * req_id:  REQ-L2-ICD-001 (ICD CRUD + immutable versioning),
 *          REQ-L1-028 (ICD-Verwaltung), REQ-050 (Container/Presenter split)
 *
 * HONEST SCOPE — derived from the two real call sites, not from the plan text
 * -------------------------------------------------------------------------
 * `IcdView` (create dialog) and `IcdDetailPane` (new-version form) each carried
 * the *same* six contract controls, verified line by line before extraction:
 *
 *   - the direction `<select>` over two fixed options,
 *   - the interface-type `<select>` over a translated placeholder plus six
 *     fixed English domain terms (Provides / Requires / Event In / Event Out /
 *     Data / Control),
 *   - the contract `<textarea rows={4}>` and the three one-per-line list
 *     textareas (`rows={2}`) for preconditions, postconditions, invariants.
 *
 * Only those fields and the two option lists are shared. What deliberately
 * stays in the hosts:
 *   - `IcdView` keeps all six form values as individual `useState` setters, its
 *     `resetCreateForm` reset, the `handleCreate` validation (name/source/
 *     target, same-endpoint guard) and the payload building (`parseListField`,
 *     `interface_type.trim()`); this component only reports partial patches.
 *   - `IcdDetailPane` keeps the `showNewVersion` toggle, `formError`, the
 *     submit/cancel pair and its `nv*` props (the `IcdDetailPaneProps` surface
 *     is unchanged — no consumer had to be touched).
 *
 * Pinned legacy ids (byte-identity, not a derived pattern)
 * -------------------------------------------------------
 * The six control ids were never a uniform `${idPrefix}-<field>` scheme, and
 * e2e/unit selectors depend on the exact strings, so the per-field suffixes are
 * pinned per variant instead of derived:
 *
 *   dialog  icd-direction  icd-interface-type  icd-contract
 *           icd-preconditions  icd-postconditions  icd-invariants
 *   inline  icd-nv-direction  icd-nv-interface-type  icd-nv-contract
 *           icd-nv-pre  icd-nv-post  icd-nv-inv
 *
 * `data-testid`s follow the same idea (`…-direction-select`,
 * `…-contract-textarea`, dialog `…-preconditions-input` vs. inline
 * `…-pre-input`). `htmlFor` on every label is the control's own id.
 *
 * Why the `inline` variant keeps inline styles
 * ---------------------------------------------
 * The new-version form still styles its labels/inputs with the hoisted
 * `labelStyle` / `inputStyle` objects from `icd-view-shared.ts`, while the
 * create dialog uses the `.fieldLabel` / `.fieldInput` / `.fieldTextarea`
 * classes of `IcdView.module.css`. Migrating the inline variant onto a CSS
 * module would change the rendered styles (and the `style` attribute the file's
 * own ratchet comments depend on) with no e2e coverage to prove the result —
 * see §6.2 of the frontend code-health plan, which keeps this divergence on
 * purpose. The presentational differences the call sites genuinely have
 * (class names, the dialog's two placeholders, the new-version textarea's
 * `font-family` class) are therefore carried by `variant`, not unified away.
 */

import { useTranslation } from "react-i18next";
import { inputStyle, labelStyle } from "./icd-view-shared";
import detailStyles from "./IcdDetailPane.module.css";
import viewStyles from "./IcdView.module.css";

export interface IcdContractValue {
  direction: "unidirectional" | "bidirectional";
  interfaceType: string;
  contract: string;
  /** One entry per line — serialized/parsed by the host (`joinListField`). */
  preconditions: string;
  postconditions: string;
  invariants: string;
}

export interface IcdContractFieldsProps {
  value: IcdContractValue;
  /** Partial update — the host keeps ownership of its own state. */
  onChange: (patch: Partial<IcdContractValue>) => void;
  /** `id`/`htmlFor` prefix: "icd" (dialog) or "icd-nv" (new version). */
  idPrefix: string;
  /** `data-testid` prefix: "icd" or "icd-nv" (keeps e2e selectors stable). */
  testIdPrefix: string;
  /** "dialog" = IcdView CSS-module classes, "inline" = labelStyle/inputStyle. */
  variant: "dialog" | "inline";
  /** Reserved for a future read-only state; neither host disables the fields. */
  disabled?: boolean;
}

export const ICD_DIRECTION_OPTIONS: ReadonlyArray<{
  value: IcdContractValue["direction"];
  labelKey: string;
}> = [
  { value: "unidirectional", labelKey: "icds.directionUnidirectional" },
  { value: "bidirectional", labelKey: "icds.directionBidirectional" },
];

export interface IcdInterfaceTypeOption {
  value: string;
  /** i18n key — only the placeholder is translated. */
  labelKey?: string;
  /** Fixed English domain term, rendered verbatim as both hosts did. */
  label?: string;
}

export const ICD_INTERFACE_TYPE_OPTIONS: ReadonlyArray<IcdInterfaceTypeOption> = [
  { value: "", labelKey: "icds.selectInterfaceType" },
  { value: "provides", label: "Provides" },
  { value: "requires", label: "Requires" },
  { value: "event-in", label: "Event In" },
  { value: "event-out", label: "Event Out" },
  { value: "data", label: "Data" },
  { value: "control", label: "Control" },
];

/** Pinned `id` suffixes — see "Pinned legacy ids" in the header comment. */
const VARIANT_ID_SUFFIX: Record<
  IcdContractFieldsProps["variant"],
  Record<keyof IcdContractValue, string>
> = {
  dialog: {
    direction: "direction",
    interfaceType: "interface-type",
    contract: "contract",
    preconditions: "preconditions",
    postconditions: "postconditions",
    invariants: "invariants",
  },
  inline: {
    direction: "direction",
    interfaceType: "interface-type",
    contract: "contract",
    preconditions: "pre",
    postconditions: "post",
    invariants: "inv",
  },
};

/** Pinned `data-testid` suffixes — same values as the pre-extraction hosts. */
const VARIANT_TESTID_SUFFIX: Record<
  IcdContractFieldsProps["variant"],
  Record<keyof IcdContractValue, string>
> = {
  dialog: {
    direction: "direction-select",
    interfaceType: "interface-type-select",
    contract: "contract-textarea",
    preconditions: "preconditions-input",
    postconditions: "postconditions-input",
    invariants: "invariants-input",
  },
  inline: {
    direction: "direction-select",
    interfaceType: "interface-type-select",
    contract: "contract-textarea",
    preconditions: "pre-input",
    postconditions: "post-input",
    invariants: "inv-input",
  },
};

export function IcdContractFields({
  value,
  onChange,
  idPrefix,
  testIdPrefix,
  variant,
  disabled,
}: IcdContractFieldsProps): JSX.Element {
  const { t } = useTranslation();

  const isDialog = variant === "dialog";
  const idSuffix = VARIANT_ID_SUFFIX[variant];
  const testIdSuffix = VARIANT_TESTID_SUFFIX[variant];

  const id = (field: keyof IcdContractValue): string =>
    `${idPrefix}-${idSuffix[field]}`;
  const testId = (field: keyof IcdContractValue): string =>
    `${testIdPrefix}-${testIdSuffix[field]}`;

  const labelClassName = isDialog ? viewStyles.fieldLabel : undefined;
  const labelStyleProp = isDialog ? undefined : labelStyle;
  const selectClassName = isDialog ? viewStyles.fieldInput : undefined;
  const selectStyle = isDialog ? undefined : inputStyle;
  const textareaClassName = isDialog
    ? viewStyles.fieldTextarea
    : detailStyles.newVersionTextarea;
  const textareaStyle = isDialog ? undefined : inputStyle;

  const body = (
    <>
      <label
        htmlFor={id("direction")}
        className={labelClassName}
        style={labelStyleProp}
      >
        {t("icds.direction")}
      </label>
      <select
        id={id("direction")}
        data-testid={testId("direction")}
        value={value.direction}
        onChange={(e) =>
          onChange({
            direction: e.target.value as IcdContractValue["direction"],
          })
        }
        className={selectClassName}
        style={selectStyle}
        disabled={disabled}
      >
        {ICD_DIRECTION_OPTIONS.map((option) => (
          <option key={option.value} value={option.value}>
            {t(option.labelKey)}
          </option>
        ))}
      </select>

      <label
        htmlFor={id("interfaceType")}
        className={labelClassName}
        style={labelStyleProp}
      >
        {t("icds.interfaceType")}
      </label>
      <select
        id={id("interfaceType")}
        data-testid={testId("interfaceType")}
        value={value.interfaceType}
        onChange={(e) => onChange({ interfaceType: e.target.value })}
        className={selectClassName}
        style={selectStyle}
        disabled={disabled}
      >
        {ICD_INTERFACE_TYPE_OPTIONS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.labelKey ? t(option.labelKey) : option.label}
          </option>
        ))}
      </select>

      <label
        htmlFor={id("contract")}
        className={labelClassName}
        style={labelStyleProp}
      >
        {t("icds.contract")}
      </label>
      <textarea
        id={id("contract")}
        data-testid={testId("contract")}
        value={value.contract}
        onChange={(e) => onChange({ contract: e.target.value })}
        placeholder={isDialog ? t("icds.contractPlaceholder") : undefined}
        rows={4}
        className={textareaClassName}
        style={textareaStyle}
        disabled={disabled}
      />

      <label
        htmlFor={id("preconditions")}
        className={labelClassName}
        style={labelStyleProp}
      >
        {t("icds.preconditions")}
      </label>
      <textarea
        id={id("preconditions")}
        data-testid={testId("preconditions")}
        value={value.preconditions}
        onChange={(e) => onChange({ preconditions: e.target.value })}
        rows={2}
        className={textareaClassName}
        style={textareaStyle}
        placeholder={isDialog ? t("icds.onePerLinePlaceholder") : undefined}
        disabled={disabled}
      />

      <label
        htmlFor={id("postconditions")}
        className={labelClassName}
        style={labelStyleProp}
      >
        {t("icds.postconditions")}
      </label>
      <textarea
        id={id("postconditions")}
        data-testid={testId("postconditions")}
        value={value.postconditions}
        onChange={(e) => onChange({ postconditions: e.target.value })}
        rows={2}
        className={textareaClassName}
        style={textareaStyle}
        placeholder={isDialog ? t("icds.onePerLinePlaceholder") : undefined}
        disabled={disabled}
      />

      <label
        htmlFor={id("invariants")}
        className={labelClassName}
        style={labelStyleProp}
      >
        {t("icds.invariants")}
      </label>
      <textarea
        id={id("invariants")}
        data-testid={testId("invariants")}
        value={value.invariants}
        onChange={(e) => onChange({ invariants: e.target.value })}
        rows={2}
        className={textareaClassName}
        style={textareaStyle}
        placeholder={isDialog ? t("icds.onePerLinePlaceholder") : undefined}
        disabled={disabled}
      />
    </>
  );

  // The new-version form wrapped its fields in one unclassed <div>; the create
  // dialog rendered them flat inside its form. Keep both shapes — an added
  // wrapper in the dialog would grow that form's DOM for no gain.
  return isDialog ? body : <div>{body}</div>;
}
