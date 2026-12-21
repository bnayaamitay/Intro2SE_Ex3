// Minimal heap-free JSON reader (enough for the class contract messages).
// Nodes live in a fixed pool; strings are slices of the input buffer (escape
// sequences are kept raw, which is fine for contract ids/names).
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace sed {

struct JNode {
  enum Type : uint8_t { NUL, BOOL, NUM, STR, ARR, OBJ };
  double num = 0;
  const char* str = nullptr;  // STR: value slice
  const char* key = nullptr;  // key of this node inside its parent object
  int len = 0;
  int16_t keylen = 0;
  int16_t child = -1;         // first child (ARR/OBJ)
  int16_t next = -1;          // next sibling
  int16_t count = 0;          // number of children
  Type type = NUL;
  bool boolean = false;
};

class Json {
 public:
  static const int MAX_NODES = 512;   // 16 KB: a 16-car config with explicit floor lists
  // Parse `text`; returns root index or -1 (see error()).
  int parse(const char* text);
  const char* error() const { return err_; }
  const JNode& node(int i) const { return nodes_[i]; }
  int get(int obj, const char* key) const;          // -1 if missing
  int at(int arr, int index) const;                 // -1 if out of range
  bool isInt(int i) const;                          // NUM with integral value
  bool strEq(int i, const char* s) const;
  int keyCount(int obj) const { return obj >= 0 ? nodes_[obj].count : 0; }
  // true if every key of `obj` is in the null-terminated list `allowed`
  bool onlyKeys(int obj, const char* const* allowed) const;

 private:
  int value();
  int alloc();
  void ws();
  bool lit(const char* s);
  int str(const char** out, int* len);
  JNode nodes_[MAX_NODES];
  int used_ = 0;
  const char* p_ = nullptr;
  const char* err_ = nullptr;
};

}  // namespace sed
