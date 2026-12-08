#include "bootcore.h"

_Static_assert(sizeof(struct mo_boot_args) == 1152, "boot argument size");
_Static_assert(offsetof(struct mo_boot_args, virtual_base) == 8, "virtual base offset");
_Static_assert(offsetof(struct mo_boot_args, video) == 40, "video offset");
_Static_assert(offsetof(struct mo_boot_args, device_tree) == 96, "device tree offset");
_Static_assert(offsetof(struct mo_boot_args, command_line) == 108, "command line offset");
_Static_assert(offsetof(struct mo_boot_args, boot_flags) == 1136, "flags offset");
_Static_assert(offsetof(struct mo_boot_args, actual_memory_size) == 1144, "actual memory offset");

static int range_end(struct mo_range range, uint64_t *end)
{
    if (!range.size || range.base > UINT64_MAX - range.size)
        return 0;
    *end = range.base + range.size;
    return 1;
}

static int overlap(struct mo_range left, struct mo_range right)
{
    uint64_t left_end, right_end;
    if (!range_end(left, &left_end) || !range_end(right, &right_end))
        return 1;
    return left.base < right_end && right.base < left_end;
}

static int align_page(uint64_t value, uint64_t *result)
{
    if (value > UINT64_MAX - (MO_PAGE - 1))
        return 0;
    *result = (value + MO_PAGE - 1) & ~(MO_PAGE - 1);
    return 1;
}

static int command_valid(const char *command)
{
    const char expected[] = MO_RAM_COMMAND;
    size_t index;
    if (!command)
        return 0;
    for (index = 0; index < sizeof(expected); index++)
        if (command[index] != expected[index])
            return 0;
    return 1;
}

static enum mo_status allocation_valid(const struct mo_plan *plan, struct mo_range range)
{
    uint64_t end, managed_end;
    size_t index;
    if (!range_end(range, &end))
        return MO_OVERFLOW;
    if (!range_end((struct mo_range){plan->physical_base, plan->memory_size}, &managed_end))
        return MO_OVERFLOW;
    if (range.base < plan->physical_base || end > managed_end)
        return MO_OUTSIDE_RAM;
    for (index = 0; index < plan->excluded_count; index++)
        if (overlap(range, plan->excluded[index]))
            return MO_OVERLAP;
    return MO_OK;
}

enum mo_status mo_validate(const struct mo_plan *plan, struct mo_layout *layout)
{
    uint64_t managed_end, bank_end, segment_end, kernel_end = 0, adt_end, top;
    uint64_t destinations[16], entry_offset;
    size_t index, other;
    int bank_found = 0, entry_found = 0;
    struct mo_layout result;
    enum mo_status status;
    if (!plan || !layout || !plan->segments || !plan->banks ||
        !plan->segment_count || plan->segment_count > 16 ||
        !plan->bank_count || plan->bank_count > 8 || plan->excluded_count > 32 ||
        (plan->excluded_count && !plan->excluded) ||
        !plan->device_tree || !plan->device_tree_size || plan->device_tree_size > 1024 * 1024)
        return MO_INVALID;
    if (!command_valid(plan->command_line))
        return MO_BAD_COMMAND;
    if (plan->virtual_base % UINT64_C(0x2000000) || plan->physical_base % MO_PAGE ||
        plan->memory_size % MO_PAGE || plan->entry % 4)
        return MO_INVALID;
    if (!range_end((struct mo_range){plan->physical_base, plan->memory_size}, &managed_end))
        return MO_OVERFLOW;
    if (!range_end((struct mo_range){plan->virtual_base, plan->memory_size}, &bank_end))
        return MO_OVERFLOW;
    for (index = 0; index < plan->bank_count; index++) {
        if (!range_end(plan->banks[index], &bank_end))
            return MO_OVERFLOW;
        if (plan->physical_base >= plan->banks[index].base && managed_end <= bank_end)
            bank_found = 1;
        for (other = 0; other < index; other++)
            if (overlap(plan->banks[index], plan->banks[other]))
                return MO_OVERLAP;
    }
    if (!bank_found)
        return MO_OUTSIDE_RAM;
    for (index = 0; index < plan->excluded_count; index++) {
        if (!range_end(plan->excluded[index], &bank_end))
            return MO_OVERFLOW;
        if (overlap((struct mo_range){plan->physical_base, plan->memory_size}, plan->excluded[index]))
            return MO_OVERLAP;
    }
    for (index = 0; index < plan->segment_count; index++) {
        const struct mo_segment *segment = &plan->segments[index];
        if (!segment->size || segment->virtual_address < plan->virtual_base ||
            segment->virtual_address % MO_PAGE || segment->data_size > segment->size ||
            (segment->data_size && !segment->data) || segment->executable > 1)
            return MO_INVALID;
        if (!range_end((struct mo_range){segment->virtual_address, segment->size}, &segment_end))
            return MO_OVERFLOW;
        if (segment_end > kernel_end)
            kernel_end = segment_end;
        entry_offset = segment->virtual_address - plan->virtual_base;
        if (entry_offset > UINT64_MAX - plan->physical_base)
            return MO_OVERFLOW;
        destinations[index] = plan->physical_base + entry_offset;
        status = allocation_valid(plan, (struct mo_range){destinations[index], segment->size});
        if (status != MO_OK)
            return status;
        for (other = 0; other < index; other++)
            if (overlap((struct mo_range){destinations[index], segment->size},
                        (struct mo_range){destinations[other], plan->segments[other].size}))
                return MO_OVERLAP;
        if (segment->executable && plan->entry >= segment->virtual_address &&
            plan->entry - segment->virtual_address < segment->data_size &&
            segment->data_size - (plan->entry - segment->virtual_address) >= 4)
            entry_found = 1;
    }
    if (!entry_found)
        return MO_BAD_ENTRY;
    if (!align_page(kernel_end, &kernel_end) || kernel_end < plan->virtual_base ||
        kernel_end - plan->virtual_base > UINT64_MAX - plan->physical_base)
        return MO_OVERFLOW;
    result.device_tree_physical = plan->physical_base + (kernel_end - plan->virtual_base);
    if (!range_end((struct mo_range){result.device_tree_physical, plan->device_tree_size}, &adt_end) ||
        !align_page(adt_end, &result.boot_args_physical) ||
        !range_end((struct mo_range){result.boot_args_physical, MO_PAGE}, &top))
        return MO_OVERFLOW;
    result.top_of_kernel_data = top;
    status = allocation_valid(plan, (struct mo_range){result.device_tree_physical, top - result.device_tree_physical});
    if (status != MO_OK)
        return status;
    if (result.device_tree_physical - plan->physical_base > UINT64_MAX - plan->virtual_base)
        return MO_OVERFLOW;
    *layout = result;
    return MO_OK;
}

static void copy_bytes(uint8_t *target, const uint8_t *source, size_t count)
{
    size_t index;
    for (index = 0; index < count; index++)
        target[index] = source[index];
}

static void zero_bytes(uint8_t *target, size_t count)
{
    size_t index;
    for (index = 0; index < count; index++)
        target[index] = 0;
}

static int source_in_arena(const uint8_t *source, size_t size, const uint8_t *arena, size_t arena_size)
{
    if (!size)
        return 0;
    return overlap((struct mo_range){(uintptr_t)source, size},
                   (struct mo_range){(uintptr_t)arena, arena_size});
}

enum mo_status mo_simulate(const struct mo_plan *plan, uint8_t *arena, size_t arena_size,
                           mo_entry_callback entry, void *context)
{
    struct mo_layout layout;
    struct mo_boot_args *arguments;
    size_t index;
    uint64_t offset;
    enum mo_status status = mo_validate(plan, &layout);
    if (status != MO_OK)
        return status;
    if (!arena || !entry || (uintptr_t)arena % _Alignof(struct mo_boot_args) ||
        plan->memory_size > arena_size || source_in_arena(plan->device_tree, plan->device_tree_size, arena, arena_size) ||
        source_in_arena((const uint8_t *)plan, sizeof(*plan), arena, arena_size) ||
        source_in_arena((const uint8_t *)plan->segments, plan->segment_count * sizeof(*plan->segments), arena, arena_size))
        return MO_BAD_ARENA;
    for (index = 0; index < plan->segment_count; index++)
        if (source_in_arena(plan->segments[index].data, plan->segments[index].data_size, arena, arena_size))
            return MO_BAD_ARENA;
    for (index = 0; index < plan->segment_count; index++) {
        const struct mo_segment *segment = &plan->segments[index];
        offset = segment->virtual_address - plan->virtual_base;
        zero_bytes(arena + offset, (size_t)segment->size);
        copy_bytes(arena + offset, segment->data, segment->data_size);
    }
    offset = layout.device_tree_physical - plan->physical_base;
    zero_bytes(arena + offset, (size_t)(layout.top_of_kernel_data - layout.device_tree_physical));
    copy_bytes(arena + offset, plan->device_tree, plan->device_tree_size);
    arguments = (struct mo_boot_args *)(arena + layout.boot_args_physical - plan->physical_base);
    arguments->revision = 2;
    arguments->version = 2;
    arguments->virtual_base = plan->virtual_base;
    arguments->physical_base = plan->physical_base;
    arguments->memory_size = plan->memory_size;
    arguments->top_of_kernel_data = layout.top_of_kernel_data;
    arguments->device_tree = plan->virtual_base + (layout.device_tree_physical - plan->physical_base);
    arguments->device_tree_size = (uint32_t)plan->device_tree_size;
    arguments->actual_memory_size = plan->memory_size;
    copy_bytes((uint8_t *)arguments->command_line, (const uint8_t *)MO_RAM_COMMAND, sizeof(MO_RAM_COMMAND));
    entry(plan->physical_base + (plan->entry - plan->virtual_base), layout.boot_args_physical, context);
    return MO_OK;
}
