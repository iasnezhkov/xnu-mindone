#ifndef MINDONE_BOOTCORE18_H
#define MINDONE_BOOTCORE18_H

#include <stddef.h>
#include <stdint.h>

#define MO_PAGE UINT64_C(0x4000)
#define MO_BOOT_LINE_LENGTH 1024
#define MO_RAM_COMMAND "debug=0xc serial=3 cpus=1 keepsyms=1 rd=md0 wdt=-1"

struct mo_range {
    uint64_t base;
    uint64_t size;
};

struct mo_segment {
    uint64_t virtual_address;
    uint64_t size;
    const uint8_t *data;
    size_t data_size;
    uint32_t executable;
};

struct mo_video {
    uint64_t base;
    uint64_t display;
    uint64_t row_bytes;
    uint64_t width;
    uint64_t height;
    uint64_t depth;
};

struct mo_boot_args {
    uint16_t revision;
    uint16_t version;
    uint64_t virtual_base;
    uint64_t physical_base;
    uint64_t memory_size;
    uint64_t top_of_kernel_data;
    struct mo_video video;
    uint32_t machine_type;
    uint64_t device_tree;
    uint32_t device_tree_size;
    char command_line[MO_BOOT_LINE_LENGTH];
    uint64_t boot_flags;
    uint64_t actual_memory_size;
};

struct mo_plan {
    uint64_t virtual_base;
    uint64_t physical_base;
    uint64_t memory_size;
    uint64_t entry;
    const struct mo_segment *segments;
    size_t segment_count;
    const struct mo_range *banks;
    size_t bank_count;
    const struct mo_range *excluded;
    size_t excluded_count;
    const uint8_t *device_tree;
    size_t device_tree_size;
    const char *command_line;
};

struct mo_layout {
    uint64_t device_tree_physical;
    uint64_t boot_args_physical;
    uint64_t top_of_kernel_data;
};

enum mo_status {
    MO_OK,
    MO_INVALID,
    MO_OVERFLOW,
    MO_OUTSIDE_RAM,
    MO_OVERLAP,
    MO_BAD_ENTRY,
    MO_BAD_COMMAND,
    MO_BAD_ARENA
};

typedef void (*mo_entry_callback)(uint64_t entry_physical, uint64_t boot_args_physical, void *context);

enum mo_status mo_validate(const struct mo_plan *plan, struct mo_layout *layout);
enum mo_status mo_simulate(const struct mo_plan *plan, uint8_t *arena, size_t arena_size,
                           mo_entry_callback entry, void *context);

#endif
