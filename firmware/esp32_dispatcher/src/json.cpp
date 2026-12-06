#include "json.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

namespace sed {

int Json::parse(const char* text) {
  used_ = 0;
  err_ = nullptr;
  p_ = text;
  ws();
  int root = value();
  if (root < 0) return -1;
  ws();
  if (*p_ != 0 && *p_ != '\n' && *p_ != '\r') {
    err_ = "trailing characters";
    return -1;
  }
  return root;
}

int Json::alloc() {
  if (used_ >= MAX_NODES) {
    err_ = "too many JSON nodes";
    return -1;
  }
  nodes_[used_] = JNode();
  return used_++;
}

void Json::ws() {
  while (*p_ == ' ' || *p_ == '\t' || *p_ == '\r' || *p_ == '\n') p_++;
}

bool Json::lit(const char* s) {
  size_t n = strlen(s);
  if (strncmp(p_, s, n) == 0) {
    p_ += n;
    return true;
  }
  return false;
}

int Json::str(const char** out, int* len) {
  if (*p_ != '"') {
    err_ = "expected string";
    return -1;
  }
  const char* start = ++p_;
  while (*p_ && *p_ != '"') {
    if (*p_ == '\\' && p_[1]) p_++;
    p_++;
  }
  if (*p_ != '"') {
    err_ = "unterminated string";
    return -1;
  }
  *out = start;
  *len = (int)(p_ - start);
  p_++;
  return 0;
}

int Json::value() {
  ws();
  int i = alloc();
  if (i < 0) return -1;
  char c = *p_;
  if (c == '{' || c == '[') {
    bool obj = c == '{';
    nodes_[i].type = obj ? JNode::OBJ : JNode::ARR;
    p_++;
    ws();
    int last = -1;
    if (*p_ == (obj ? '}' : ']')) {
      p_++;
      return i;
    }
    while (true) {
      const char* k = nullptr;
      int kl = 0;
      if (obj) {
        ws();
        if (str(&k, &kl) < 0) return -1;
        ws();
        if (*p_ != ':') {
          err_ = "expected ':'";
          return -1;
        }
        p_++;
      }
      int ch = value();
      if (ch < 0) return -1;
      nodes_[ch].key = k;
      nodes_[ch].keylen = (int16_t)kl;
      if (last < 0) nodes_[i].child = (int16_t)ch;
      else nodes_[last].next = (int16_t)ch;
      last = ch;
      nodes_[i].count++;
      ws();
      if (*p_ == ',') {
        p_++;
        continue;
      }
      if (*p_ == (obj ? '}' : ']')) {
        p_++;
        return i;
      }
      err_ = "expected ',' or closing bracket";
      return -1;
    }
  }
  if (c == '"') {
    nodes_[i].type = JNode::STR;
    return str(&nodes_[i].str, &nodes_[i].len) < 0 ? -1 : i;
  }
  if (lit("true")) { nodes_[i].type = JNode::BOOL; nodes_[i].boolean = true; return i; }
  if (lit("false")) { nodes_[i].type = JNode::BOOL; return i; }
  if (lit("null")) return i;
  char* end;
  double v = strtod(p_, &end);
  if (end == p_) {
    err_ = "invalid value";
    return -1;
  }
  p_ = end;
  nodes_[i].type = JNode::NUM;
  nodes_[i].num = v;
  return i;
}

int Json::get(int obj, const char* key) const {
  if (obj < 0 || nodes_[obj].type != JNode::OBJ) return -1;
  size_t n = strlen(key);
  for (int c = nodes_[obj].child; c >= 0; c = nodes_[c].next)
    if ((size_t)nodes_[c].keylen == n && strncmp(nodes_[c].key, key, n) == 0) return c;
  return -1;
}

int Json::at(int arr, int index) const {
  if (arr < 0 || nodes_[arr].type != JNode::ARR) return -1;
  int c = nodes_[arr].child;
  for (int k = 0; c >= 0 && k < index; k++) c = nodes_[c].next;
  return c;
}

bool Json::isInt(int i) const {
  return i >= 0 && nodes_[i].type == JNode::NUM && nodes_[i].num == floor(nodes_[i].num) &&
         fabs(nodes_[i].num) < 2e9;
}

bool Json::strEq(int i, const char* s) const {
  if (i < 0 || nodes_[i].type != JNode::STR) return false;
  size_t n = strlen(s);
  return (size_t)nodes_[i].len == n && strncmp(nodes_[i].str, s, n) == 0;
}

bool Json::onlyKeys(int obj, const char* const* allowed) const {
  if (obj < 0 || nodes_[obj].type != JNode::OBJ) return false;
  for (int c = nodes_[obj].child; c >= 0; c = nodes_[c].next) {
    bool ok = false;
    for (int a = 0; allowed[a]; a++) {
      size_t n = strlen(allowed[a]);
      if ((size_t)nodes_[c].keylen == n && strncmp(nodes_[c].key, allowed[a], n) == 0) ok = true;
    }
    if (!ok) return false;
  }
  return true;
}

}  // namespace sed
