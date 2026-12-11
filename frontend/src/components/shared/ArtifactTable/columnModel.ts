/**
 * Task 4.2 — derive the table column model from the resolved attribute
 * definition (plan 2026-11-04-tabellenansicht-s4).
 *
 * Pure module, no React: the grid, the filter popover and the inline editor
 * all read their capabilities (filterable/sortable/inlineEditable) from here,
 * so the "what may this column do" answer exists exactly once.
 */

import type {
  AttributeOption,
  AttributeSpec,
  AttributeType,
} from "../../../api/attribute-definitions";
import type { FilterOperator, SortTerm, TableViewState } from "../../../api/table-views";
import type { TFunction } from "i18next";

import { enumDomainForAttribute, optionText } from "../../../utils/enumLabels";

export interface TableColumn {
  name: string;
  type: AttributeType;
  kind: "core" | "extended";
  label: string;
  editable: boolean | "workflow" | "system" | "automation";
  options?: AttributeOption[];
  filterable: boolean;
  sortable: boolean;
  inlineEditable: boolean;
  /**
   * The definition section the attribute belongs to (`identification`,
   * `content`, `classification`, …). The grid uses it to find the column that
   * carries the row's identity so it can stay pinned while the table scrolls
   * horizontally (#2107). Optional because callers that only need the filter
   * or sort capabilities do not care where a field lives.
   */
  section?: string;
}

/**
 * Mirrors the backend `FILTER_OPERATORS_BY_TYPE` (the single source of truth
 * behind `GET /filters/capabilities/`): which operators are legal for a type.
 * An empty list means "not filterable in the UI".
 */
const FILTER_OPERATORS_BY_TYPE: Record<AttributeType, FilterOperator[]> = {
  text: ["==", "!=", "in", "contains", "startsWith", "endsWith", "matches"],
  textarea: ["==", "!=", "in", "contains", "startsWith", "endsWith", "matches"],
  number: ["==", "!=", "<", "<=", ">", ">=", "in"],
  boolean: ["==", "!="],
  enum: ["==", "!=", "in"],
  "multi-enum": ["==", "!=", "in"],
  date: ["==", "!=", "<", "<=", ">", ">=", "in"],
  reference: ["==", "!=", "in"],
  user: ["==", "!=", "in"],
  actor: ["==", "!=", "in"],
  "criteria-list": [],
  widget: [],
};

/** `workflow`/`system`/`automation` are owned by the server, never bulk-writable. */
export function isWorkflowOwned(attr: AttributeSpec): boolean {
  return (
    attr.editable === "workflow" || attr.editable === "system" || attr.editable === "automation"
  );
}

/**
 * #2346 — whether an attribute can be a table column at all.
 *
 * A `widget` attribute is a form-only composite renderer: it draws the fields
 * it binds (`description_editor` renders `description`, `tag_list` renders
 * `tags`) and carries no value of its own. The table nevertheless offered it as
 * a column, so Requirement and ArchitectureElement showed the header
 * "Beschreibung" twice (the widget reuses its bound field's label) with an
 * empty second cell. Excluded here once for the grid and the column picker.
 */
export function isTableColumnAttribute(attr: AttributeSpec): boolean {
  return attr.visible !== false && attr.type !== "widget";
}

export function operatorsForColumn(column: {
  type: AttributeType;
  kind: "core" | "extended";
}): FilterOperator[] {
  if (column.kind === "extended") return [];
  return FILTER_OPERATORS_BY_TYPE[column.type] ?? [];
}

/**
 * The localized label, with the field name as the last fallback (the table
 * header must always show something).
 */
export function columnLabel(attr: AttributeSpec, language: string): string {
  const localized = language.startsWith("de") ? attr.label?.de : attr.label?.en;
  return localized || attr.label?.en || attr.name;
}

function toColumn(attr: AttributeSpec, language: string): TableColumn {
  const operators = operatorsForColumn(attr);
  return {
    name: attr.name,
    type: attr.type,
    kind: attr.kind,
    label: columnLabel(attr, language),
    editable: attr.editable,
    options: attr.options?.length ? attr.options : undefined,
    filterable: operators.length > 0,
    sortable: attr.kind === "core" && attr.type !== "criteria-list" && attr.type !== "widget",
    inlineEditable: attr.editable === true && attr.kind === "core" && attr.type !== "widget",
    section: attr.section,
  };
}

/**
 * Build the rendered column list from the stored table state.
 *
 * `state.columns` is the user's **explicit visible set** in order (that is what
 * {@link ColumnPicker} writes on every toggle/reorder), so it is honoured as a
 * whitelist: a field the user unchecked must not reappear. An empty list means
 * "no choice made yet" and renders every visible, non-widget attribute in
 * definition order.
 * The fallback also covers a stored list that no longer resolves (renamed or
 * deleted attributes): a table with zero columns would be a dead end.
 */
export function buildColumns(
  attributes: AttributeSpec[],
  state: Pick<TableViewState, "columns">,
  language: string
): TableColumn[] {
  const visible = attributes.filter(isTableColumnAttribute);
  const byName = new Map(visible.map((attr) => [attr.name, attr]));
  const ordered: TableColumn[] = [];
  const seen = new Set<string>();

  const stateColumns = [...(state.columns ?? [])]
    .filter((entry) => typeof entry?.field === "string")
    .sort((a, b) => (a.order ?? 0) - (b.order ?? 0));

  for (const entry of stateColumns) {
    const attr = byName.get(entry.field);
    if (!attr || seen.has(attr.name)) continue;
    seen.add(attr.name);
    ordered.push(toColumn(attr, language));
  }

  if (ordered.length > 0) return ordered;

  return [...visible]
    .sort((a, b) => (a.order ?? 0) - (b.order ?? 0))
    .map((attr) => toColumn(attr, language));
}

/** Sort terms for the columns a table can actually order by. */
export function sortableColumns(columns: TableColumn[]): TableColumn[] {
  return columns.filter((column) => column.sortable);
}

/** Normalise a stored sort list, dropping terms for unknown/non-sortable fields. */
export function normaliseSort(sort: SortTerm[] | undefined, columns: TableColumn[]): SortTerm[] {
  if (!sort) return [];
  const sortable = new Set(sortableColumns(columns).map((c) => c.name));
  return sort.filter(
    (term) => sortable.has(term.field) && (term.dir === "asc" || term.dir === "desc")
  );
}

export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (Array.isArray(value)) return value.map(formatValue).join(", ");
  if (typeof value === "object") return "";
  return String(value);
}

/**
 * #2116 — a table cell must show the same label the form and the filter show.
 *
 * The table used to print the raw value of every non-`status` column, so the
 * requirement table read "Functional", "SyReq", "1", "derived_type" next to a
 * correctly labelled status. Enum columns now resolve through the one registry
 * in `utils/enumLabels.ts` (or, for an unregistered attribute, through the
 * definition's own option label) — never the wire token.
 */
export function formatCell(
  column: TableColumn,
  value: unknown,
  t: TFunction,
  language: string
): string {
  // `enumDomainForAttribute` is consulted for EVERY column, not only for
  // `type === "enum"`: `Requirement.category` is a free `CharField` that some
  // workspace definitions still type as `text` (issue #889), so gating on the
  // column type would keep showing "Functional" in the table.
  const isEnumColumn = column.type === "enum" || column.type === "multi-enum";
  if (enumDomainForAttribute(column.name) || isEnumColumn) {
    const entries = Array.isArray(value) ? value : [value];
    return entries
      .map((entry) => {
        if (entry === null || entry === undefined || entry === "") return "";
        const raw = String(entry);
        const option = column.options?.find((candidate) => candidate.value === raw) ?? {
          value: raw,
        };
        return optionText(t, column.name, option, language);
      })
      .filter(Boolean)
      .join(", ");
  }
  return formatValue(value);
}
