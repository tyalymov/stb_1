#pragma once

// A recursive instantiation: each Chain<N> needs Chain<N - 1>, so Clang
// instantiates 400 classes and the header costs a measurable time.
template <int N>
struct Chain {
  static constexpr int value = Chain<N - 1>::value + N;
};

template <>
struct Chain<0> {
  static constexpr int value = 0;
};

constexpr int heavy_value = Chain<400>::value;
