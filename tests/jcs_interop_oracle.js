"use strict";

// Independent cross-language oracle for the deliberately restricted signed
// payload profile. Input is a JSON object; output is sorted compact JSON.
let input = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", chunk => { input += chunk; });
process.stdin.on("end", () => {
  const value = JSON.parse(input);
  if (value === null || Array.isArray(value) || typeof value !== "object") {
    throw new Error("object_required");
  }
  const keys = Object.keys(value).sort();
  const sorted = {};
  for (const key of keys) {
    const item = value[key];
    if (typeof item === "string") {
      if (!/^[\x00-\x7f]*$/.test(item)) throw new Error("ascii_only");
    } else if (!Number.isSafeInteger(item)) {
      throw new Error("safe_integer_or_ascii_string_required");
    }
    sorted[key] = item;
  }
  process.stdout.write(JSON.stringify(sorted));
});
