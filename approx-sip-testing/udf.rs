use xxhash_rust::xxh3::xxh3_64;

#[inline]
pub fn bloom_double_hash(x: i32, hash_fn_idx: i32, filter_width_bits: i32) -> i32 {
    let width = filter_width_bits as u32;

    // 1) Fast 64-bit hash
    let h = xxh3_64(&x.to_le_bytes());

    // 2) Split into two 32-bit parts
    let h1 = h as u32;
    let mut h2 = (h >> 32) as u32;

    // avoid degenerate step
    if h2 == 0 {
        h2 = 0x9e3779b9;
    }

    // 3) double hashing
    let idx = h1.wrapping_add((hash_fn_idx as u32).wrapping_mul(h2));

    // 4) mask (fast mod because power of 2)
    (idx & (width - 1)) as i32
}

pub fn cmpt_1_14(x: i32) -> i32 {
    bloom_double_hash(x, 0, 32768 / 2)
}

pub fn cmpt_1_10(x: i32) -> i32 {
    bloom_double_hash(x, 0, 1024)
}
