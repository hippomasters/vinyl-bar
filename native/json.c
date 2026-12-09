/* Vinyl Bar: minimal strict JSON reader. See json.h. */
#include "json.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define MAX_DEPTH 32

typedef struct {
  const char *p;
} reader;

typedef struct {
  char *buf;
  size_t len, cap;
  bool oom;
} sbuf;

static void sb_put(sbuf *b, const char *s, size_t n) {
  if (b->oom) return;
  if (b->len + n + 1 > b->cap) {
    size_t cap = b->cap ? b->cap * 2 : 64;
    while (cap < b->len + n + 1) cap *= 2;
    char *nb = realloc(b->buf, cap);
    if (!nb) {
      b->oom = true;
      return;
    }
    b->buf = nb;
    b->cap = cap;
  }
  memcpy(b->buf + b->len, s, n);
  b->len += n;
  b->buf[b->len] = 0;
}

static void sb_utf8(sbuf *b, uint32_t c) {
  char out[4];
  size_t n;
  if (c < 0x80) {
    out[0] = (char)c;
    n = 1;
  } else if (c < 0x800) {
    out[0] = (char)(0xC0 | (c >> 6));
    out[1] = (char)(0x80 | (c & 0x3F));
    n = 2;
  } else if (c < 0x10000) {
    out[0] = (char)(0xE0 | (c >> 12));
    out[1] = (char)(0x80 | ((c >> 6) & 0x3F));
    out[2] = (char)(0x80 | (c & 0x3F));
    n = 3;
  } else {
    out[0] = (char)(0xF0 | (c >> 18));
    out[1] = (char)(0x80 | ((c >> 12) & 0x3F));
    out[2] = (char)(0x80 | ((c >> 6) & 0x3F));
    out[3] = (char)(0x80 | (c & 0x3F));
    n = 4;
  }
  sb_put(b, out, n);
}

static void ws(reader *r) {
  while (*r->p == ' ' || *r->p == '\t' || *r->p == '\n' || *r->p == '\r') r->p++;
}

static int hex4(const char *s, uint32_t *out) {
  uint32_t v = 0;
  for (int i = 0; i < 4; i++) {
    char c = s[i];
    v <<= 4;
    if (c >= '0' && c <= '9')
      v |= (uint32_t)(c - '0');
    else if (c >= 'a' && c <= 'f')
      v |= (uint32_t)(c - 'a' + 10);
    else if (c >= 'A' && c <= 'F')
      v |= (uint32_t)(c - 'A' + 10);
    else
      return 0;
  }
  *out = v;
  return 1;
}

/* Reads a string at r->p (which must be '"'). With out == NULL the string is
 * only checked and skipped. */
static bool read_string(reader *r, char **out) {
  if (*r->p != '"') return false;
  r->p++;
  sbuf b = {0};
  sb_put(&b, "", 0);
  for (;;) {
    const char *start = r->p;
    while (*r->p && *r->p != '"' && *r->p != '\\') r->p++;
    if (out && r->p > start) sb_put(&b, start, (size_t)(r->p - start));
    if (*r->p == '"') {
      r->p++;
      break;
    }
    if (*r->p == 0) goto fail;
    /* backslash */
    r->p++;
    char c = *r->p++;
    switch (c) {
      case '"': sb_put(&b, "\"", 1); break;
      case '\\': sb_put(&b, "\\", 1); break;
      case '/': sb_put(&b, "/", 1); break;
      case 'b': sb_put(&b, "\b", 1); break;
      case 'f': sb_put(&b, "\f", 1); break;
      case 'n': sb_put(&b, "\n", 1); break;
      case 'r': sb_put(&b, "\r", 1); break;
      case 't': sb_put(&b, "\t", 1); break;
      case 'u': {
        uint32_t cp;
        if (!hex4(r->p, &cp)) goto fail;
        r->p += 4;
        if (cp >= 0xD800 && cp <= 0xDBFF) {
          uint32_t lo;
          if (r->p[0] == '\\' && r->p[1] == 'u' && hex4(r->p + 2, &lo) && lo >= 0xDC00 &&
              lo <= 0xDFFF) {
            r->p += 6;
            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
          } else {
            cp = 0xFFFD;
          }
        } else if ((cp >= 0xDC00 && cp <= 0xDFFF) || cp == 0) {
          cp = 0xFFFD;
        }
        sb_utf8(&b, cp);
        break;
      }
      default:
        goto fail;
    }
  }
  if (b.oom) goto fail;
  if (out)
    *out = b.buf;
  else
    free(b.buf);
  return true;
fail:
  free(b.buf);
  return false;
}

static bool is_digit(char c) { return c >= '0' && c <= '9'; }

static bool read_number(reader *r, double *out) {
  const char *s = r->p;
  if (*r->p == '-') r->p++;
  if (*r->p == '0') {
    r->p++;
  } else if (is_digit(*r->p)) {
    while (is_digit(*r->p)) r->p++;
  } else {
    return false;
  }
  if (*r->p == '.') {
    r->p++;
    if (!is_digit(*r->p)) return false;
    while (is_digit(*r->p)) r->p++;
  }
  if (*r->p == 'e' || *r->p == 'E') {
    r->p++;
    if (*r->p == '+' || *r->p == '-') r->p++;
    if (!is_digit(*r->p)) return false;
    while (is_digit(*r->p)) r->p++;
  }
  if (out) {
    char tmp[64];
    size_t n = (size_t)(r->p - s);
    if (n >= sizeof tmp) return false;
    memcpy(tmp, s, n);
    tmp[n] = 0;
    /* JSON numbers have no locale; strtod with a '.' is fine in the C
     * locale, and we avoid it in others by parsing by hand. */
    double v = 0, scale = 1;
    const char *q = tmp;
    bool neg = *q == '-';
    if (neg) q++;
    while (is_digit(*q)) v = v * 10 + (*q++ - '0');
    if (*q == '.') {
      q++;
      while (is_digit(*q)) {
        scale /= 10;
        v += (*q++ - '0') * scale;
      }
    }
    if (*q == 'e' || *q == 'E') {
      q++;
      bool eneg = *q == '-';
      if (*q == '+' || *q == '-') q++;
      int e = 0;
      while (is_digit(*q) && e < 400) e = e * 10 + (*q++ - '0');
      while (e-- > 0) v = eneg ? v / 10 : v * 10;
    }
    *out = neg ? -v : v;
  }
  return true;
}

static bool literal(reader *r, const char *word) {
  size_t n = strlen(word);
  if (strncmp(r->p, word, n) != 0) return false;
  r->p += n;
  return true;
}

static bool skip_value(reader *r, int depth);

static bool skip_container(reader *r, int depth, char close, bool keys) {
  if (depth >= MAX_DEPTH) return false;
  r->p++;
  ws(r);
  if (*r->p == close) {
    r->p++;
    return true;
  }
  for (;;) {
    ws(r);
    if (keys) {
      if (!read_string(r, NULL)) return false;
      ws(r);
      if (*r->p++ != ':') return false;
      ws(r);
    }
    if (!skip_value(r, depth + 1)) return false;
    ws(r);
    if (*r->p == ',') {
      r->p++;
      continue;
    }
    if (*r->p == close) {
      r->p++;
      return true;
    }
    return false;
  }
}

static bool skip_value(reader *r, int depth) {
  switch (*r->p) {
    case '"': return read_string(r, NULL);
    case '{': return skip_container(r, depth, '}', true);
    case '[': return skip_container(r, depth, ']', false);
    case 't': return literal(r, "true");
    case 'f': return literal(r, "false");
    case 'n': return literal(r, "null");
    default: return read_number(r, NULL);
  }
}

void vb_status_clear(vb_status *st) {
  free(st->text);
  free(st->alt);
  free(st->klass);
  free(st->tooltip);
  st->text = st->alt = st->klass = st->tooltip = NULL;
}

bool vb_status_parse(const char *line, vb_status *out) {
  vb_status st = {0};
  if (!line) return false;
  reader r = {line};
  ws(&r);
  if (*r.p != '{') return false;
  r.p++;
  ws(&r);
  if (*r.p == '}') {
    r.p++;
    goto done;
  }
  for (;;) {
    char *key = NULL;
    ws(&r);
    if (!read_string(&r, &key)) goto fail;
    ws(&r);
    if (*r.p++ != ':') {
      free(key);
      goto fail;
    }
    ws(&r);
    char **slot = NULL;
    if (strcmp(key, "text") == 0)
      slot = &st.text;
    else if (strcmp(key, "alt") == 0)
      slot = &st.alt;
    else if (strcmp(key, "class") == 0)
      slot = &st.klass;
    else if (strcmp(key, "tooltip") == 0)
      slot = &st.tooltip;
    free(key);
    if (slot && *r.p == '"') {
      char *value = NULL;
      if (!read_string(&r, &value)) goto fail;
      free(*slot);
      *slot = value;
    } else if (!skip_value(&r, 1)) {
      goto fail;
    }
    ws(&r);
    if (*r.p == ',') {
      r.p++;
      continue;
    }
    if (*r.p == '}') {
      r.p++;
      break;
    }
    goto fail;
  }
done:
  ws(&r);
  if (*r.p != 0) goto fail;
  *out = st;
  return true;
fail:
  vb_status_clear(&st);
  return false;
}

static bool only_ws_left(reader *r) {
  ws(r);
  return *r->p == 0;
}

bool vb_json_string(const char *json, char **out) {
  if (!json) return false;
  reader r = {json};
  ws(&r);
  char *s = NULL;
  if (!read_string(&r, &s)) return false;
  if (!only_ws_left(&r)) {
    free(s);
    return false;
  }
  *out = s;
  return true;
}

bool vb_json_bool(const char *json, bool *out) {
  if (!json) return false;
  reader r = {json};
  ws(&r);
  bool v;
  if (literal(&r, "true"))
    v = true;
  else if (literal(&r, "false"))
    v = false;
  else
    return false;
  if (!only_ws_left(&r)) return false;
  *out = v;
  return true;
}

bool vb_json_number(const char *json, double *out) {
  if (!json) return false;
  reader r = {json};
  ws(&r);
  double v;
  if (!read_number(&r, &v)) return false;
  if (!only_ws_left(&r)) return false;
  *out = v;
  return true;
}
