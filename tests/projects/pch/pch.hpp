#pragma once

// Precompiled for app and tool. No standard header, so the result does not
// depend on the C++ library.
template <int N>
struct Sum {
    static constexpr int value = N + Sum<N - 1>::value;
};

template <>
struct Sum<0> {
    static constexpr int value = 0;
};
