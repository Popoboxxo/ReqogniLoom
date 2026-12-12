/**
 * AUD-047: forbid hand-rolled error-shape casts.
 *
 * The recurring anti-pattern is
 *
 *     const msg = (err as { error?: { message?: string } })?.error?.message ?? String(err);
 *
 * which bypasses the canonical helpers in `src/utils/userErrorMessage.ts` and
 * ends in `[object Object]` whenever the thrown value is a plain body without
 * a `message`. The canonical helpers read every shape the transports throw
 * (typed `ApiRequestError`, canonical envelope, flat legacy envelope, DRF
 * `{detail}`) and classify transport failures.
 *
 * The rule reports a `TSAsExpression` whose asserted type (directly, or as a
 * union member) is an object literal with an `error` property that is itself
 * an object literal. Reads like `{ status?: unknown; error?: unknown }` stay
 * allowed — they do not assume the inner shape.
 *
 * New occurrences fail; the frozen backlog carriers are listed in
 * `legacy-error-cast-files.js` and are switched off in `eslint.config.js`.
 * Burn the list down by migrating a file to `toUserErrorMessage(err, t)`.
 */

/**
 * Whether `type` is an object literal declaring `error` as another object
 * literal (recursing through unions and parentheses).
 */
function declaresErrorObjectLiteral(type) {
  if (!type) return false;
  if (type.type === "TSUnionType") return type.types.some(declaresErrorObjectLiteral);
  if (type.type === "TSParenthesizedType") {
    return declaresErrorObjectLiteral(type.typeAnnotation);
  }
  if (type.type !== "TSTypeLiteral") return false;
  return type.members.some(
    (member) =>
      member.type === "TSPropertySignature" &&
      member.key?.type === "Identifier" &&
      member.key.name === "error" &&
      declaresObjectLiteral(member.typeAnnotation?.typeAnnotation)
  );
}

/** Whether `type` is (or contains) an object literal. */
function declaresObjectLiteral(type) {
  if (!type) return false;
  if (type.type === "TSUnionType") return type.types.some(declaresObjectLiteral);
  if (type.type === "TSParenthesizedType") {
    return declaresObjectLiteral(type.typeAnnotation);
  }
  return type.type === "TSTypeLiteral";
}

export const noLegacyErrorCast = {
  meta: {
    type: "suggestion",
    docs: {
      description:
        "Use the canonical error helpers from src/utils/userErrorMessage instead of casting the error shape by hand (AUD-047).",
    },
    schema: [],
    messages: {
      useCanonicalHelper:
        "Use toUserErrorMessage(err, t) (UI) or extractApiErrorMessage(err) from src/utils/userErrorMessage instead of casting the error shape by hand.",
    },
  },
  create(context) {
    return {
      TSAsExpression(node) {
        if (declaresErrorObjectLiteral(node.typeAnnotation)) {
          context.report({ node, messageId: "useCanonicalHelper" });
        }
      },
    };
  },
};
