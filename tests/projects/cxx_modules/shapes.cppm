export module shapes;

import units;

export int square_area_mm2(int side_m) {
    return side_m * millimetres_per_metre * side_m * millimetres_per_metre;
}
