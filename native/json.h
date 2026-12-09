/* Vinyl Bar: the small part of JSON the Waybar module needs (no GLib).
 *
 * - Status lines from `vinyl-bar status`: one JSON object per line with the
 *   string fields "text", "alt", "class" and "tooltip".
 * - Waybar CFFI config values: Waybar (ABI 2) passes every value as its JSON
 *   text, for example `true\n`, `36\n` or `"vinyl-bar"\n`.
 *
 * Strings come back as malloc'ed UTF-8 (\u escapes decoded, surrogate pairs
 * joined; \u0000 and broken escapes become U+FFFD). Free with free().
 */
#pragma once

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
  char *text;
  char *alt;
  char *klass; /* "class" */
  char *tooltip;
} vb_status;

/* Parse one status line. Unknown keys and non-string values are skipped.
 * Returns false (and leaves *out empty) if the line is not a JSON object. */
bool vb_status_parse(const char *line, vb_status *out);
void vb_status_clear(vb_status *st);

/* Config values. Each returns false if the text is not exactly one JSON
 * value of that type (surrounding white space is fine). */
bool vb_json_string(const char *json, char **out);
bool vb_json_bool(const char *json, bool *out);
bool vb_json_number(const char *json, double *out);

#ifdef __cplusplus
}
#endif
