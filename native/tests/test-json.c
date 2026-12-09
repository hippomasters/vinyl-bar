/* Unit tests for json.c. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "json.h"

static int failures = 0;
static int checks = 0;

#define CHECK(cond, ...)                                              \
  do {                                                                \
    checks++;                                                         \
    if (!(cond)) {                                                    \
      failures++;                                                     \
      fprintf(stderr, "FAIL %s:%d: %s: ", __FILE__, __LINE__, #cond); \
      fprintf(stderr, __VA_ARGS__);                                   \
      fprintf(stderr, "\n");                                          \
    }                                                                 \
  } while (0)

static int streq(const char *a, const char *b) { return a && b && strcmp(a, b) == 0; }

static void test_status_line(void) {
  /* A real line from `vinyl-bar status` (json.dumps, ensure_ascii=False). */
  const char *line =
      "{\"text\": \"\xf3\xb0\xa6\x9a\", \"alt\": \"playing\", \"class\": \"playing\", "
      "\"tooltip\": \"<b>Paper Lanterns</b>\\nJuniper Vale\\nLow Tide Hours\\n<span "
      "font_family=\\\"monospace\\\" alpha=\\\"70%\\\">1:23 / 3:45</span>\"}";
  vb_status st = {0};
  CHECK(vb_status_parse(line, &st), "parse");
  CHECK(streq(st.text, "\xf3\xb0\xa6\x9a"), "text %s", st.text);
  CHECK(streq(st.alt, "playing"), "alt");
  CHECK(streq(st.klass, "playing"), "class");
  CHECK(streq(st.tooltip,
              "<b>Paper Lanterns</b>\nJuniper Vale\nLow Tide Hours\n<span "
              "font_family=\"monospace\" alpha=\"70%\">1:23 / 3:45</span>"),
        "tooltip %s", st.tooltip);
  vb_status_clear(&st);
  CHECK(st.text == NULL && st.tooltip == NULL, "clear");
}

static void test_escapes(void) {
  vb_status st = {0};
  CHECK(vb_status_parse("{\"text\":\"\\u00e9\\u2603\\ud83d\\ude00\\/\\\\\\b\\f\\r\\t\"}", &st),
        "parse");
  CHECK(streq(st.text, "\xc3\xa9\xe2\x98\x83\xf0\x9f\x98\x80/\\\b\f\r\t"), "escapes: %s", st.text);
  vb_status_clear(&st);
  /* \u0000, a lone surrogate and a bad escape become U+FFFD */
  CHECK(vb_status_parse("{\"text\":\"a\\u0000b\\ud800c\"}", &st), "parse");
  CHECK(streq(st.text, "a\xef\xbf\xbd" "b\xef\xbf\xbd" "c"), "replacement: %s", st.text);
  vb_status_clear(&st);
  CHECK(!vb_status_parse("{\"text\":\"\\x\"}", &st), "bad escape accepted");
  CHECK(!vb_status_parse("{\"text\":\"\\u12\"}", &st), "short \\u accepted");
}

static void test_other_values_are_skipped(void) {
  vb_status st = {0};
  CHECK(vb_status_parse(" { \"percentage\": -12.5e3, \"x\": [1, {\"a\": [true, false, null]}], "
                        "\"class\": \"paused\", \"tooltip\": null, \"text\": 5 } \n",
                        &st),
        "parse");
  CHECK(streq(st.klass, "paused"), "class");
  CHECK(st.text == NULL && st.tooltip == NULL, "non-strings kept");
  vb_status_clear(&st);
  /* a key given twice: the last one wins, no leak */
  CHECK(vb_status_parse("{\"class\":\"a\",\"class\":\"off\"}", &st), "dup");
  CHECK(streq(st.klass, "off"), "dup class");
  vb_status_clear(&st);
}

static void test_bad_lines(void) {
  const char *bad[] = {
      "",
      "   ",
      "not json",
      "[\"text\"]",
      "{\"text\": \"open",
      "{\"text\": \"a\"",
      "{\"text\" \"a\"}",
      "{\"text\": \"a\",}",
      "{\"text\": \"a\"} trailing",
      "{text: \"a\"}",
      "{\"a\": tru}",
      "{\"a\": -}",
      "{\"a\": 01}",
      "{\"a\": 1.}",
      "{\"a\": [1,]}",
      NULL,
  };
  for (int i = 0; bad[i]; i++) {
    vb_status st = {0};
    CHECK(!vb_status_parse(bad[i], &st), "accepted: %s", bad[i]);
    CHECK(st.text == NULL && st.klass == NULL, "partial result kept for %s", bad[i]);
  }
  /* very deep nesting is refused, not a stack overflow */
  char deep[4096];
  size_t n = 0;
  n += (size_t)snprintf(deep, sizeof deep, "{\"a\":");
  for (int i = 0; i < 1000; i++) deep[n++] = '[';
  for (int i = 0; i < 1000; i++) deep[n++] = ']';
  deep[n++] = '}';
  deep[n] = 0;
  vb_status st = {0};
  CHECK(!vb_status_parse(deep, &st), "deep nesting accepted");
  CHECK(!vb_status_parse(NULL, &st), "NULL accepted");
}

static void test_config_values(void) {
  bool b = false;
  double d = 0;
  char *s = NULL;
  CHECK(vb_json_bool("true\n", &b) && b, "true");
  CHECK(vb_json_bool(" false ", &b) && !b, "false");
  CHECK(!vb_json_bool("\"true\"\n", &b), "string as bool");
  CHECK(!vb_json_bool("1", &b), "number as bool");
  CHECK(vb_json_number("36\n", &d) && d == 36, "36");
  CHECK(vb_json_number("-2.5e1", &d) && d == -25, "-25");
  CHECK(!vb_json_number("\"36\"", &d), "string as number");
  CHECK(!vb_json_number("36px", &d), "36px");
  CHECK(vb_json_string("\"/usr/bin/vinyl-bar\"\n", &s) && streq(s, "/usr/bin/vinyl-bar"), "path");
  free(s);
  s = NULL;
  CHECK(vb_json_string("\"a \\\"b\\\"\"", &s) && streq(s, "a \"b\""), "quoted");
  free(s);
  s = NULL;
  CHECK(!vb_json_string("vinyl-bar", &s) && s == NULL, "bare word");
  CHECK(!vb_json_string("\"a\" \"b\"", &s) && s == NULL, "two strings");
  CHECK(!vb_json_string(NULL, &s), "NULL");
}

int main(void) {
  test_status_line();
  test_escapes();
  test_other_values_are_skipped();
  test_bad_lines();
  test_config_values();
  printf("%d checks, %d failed\n", checks, failures);
  return failures ? 1 : 0;
}
