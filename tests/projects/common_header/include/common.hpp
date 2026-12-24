#pragma once

// Included by every source of app.
constexpr int scale = 3;

inline int scaled(int value) { return value * scale; }
