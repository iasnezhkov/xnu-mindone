#include "bootcore.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#define ARENA_SIZE 0x20000

static _Alignas(16) uint8_t guarded[ARENA_SIZE + 32];
static uint8_t saved[sizeof(guarded)];
static const uint8_t code[] = {0x1f, 0x20, 0x03, 0xd5, 0x1f, 0x20, 0x03, 0xd5};
static const uint8_t data[] = {0x12, 0x34, 0x56};
static const uint8_t opaque_adt[] = {0x61, 0x64, 0x74};
static struct mo_segment segments[2];
static struct mo_range banks[2], excluded[2];
static struct mo_plan plan;
static unsigned callbacks, failures;

static void reset_fixture(void)
{
    memset(guarded, 0xa5, sizeof(guarded));
    memcpy(saved, guarded, sizeof(guarded));
    segments[0] = (struct mo_segment){UINT64_C(0x100000000), MO_PAGE, code, sizeof(code), 1};
    segments[1] = (struct mo_segment){UINT64_C(0x100004000), MO_PAGE, data, sizeof(data), 0};
    banks[0] = (struct mo_range){UINT64_C(0x80000000), ARENA_SIZE * 2};
    excluded[0] = (struct mo_range){UINT64_C(0x80020000), MO_PAGE};
    plan = (struct mo_plan){UINT64_C(0x100000000), UINT64_C(0x80000000), ARENA_SIZE,
                           UINT64_C(0x100000000), segments, 2, banks, 1, excluded, 1,
                           opaque_adt, sizeof(opaque_adt), MO_RAM_COMMAND};
    callbacks = 0;
}

static void entered(uint64_t entry, uint64_t arguments_pa, void *context)
{
    uint8_t *arena = context;
    const struct mo_boot_args *arguments = (const struct mo_boot_args *)(arena + arguments_pa - plan.physical_base);
    assert(entry == UINT64_C(0x80000000));
    assert(arguments_pa == UINT64_C(0x8000c000));
    assert(arguments->revision == 2 && arguments->version == 2);
    assert(arguments->virtual_base == plan.virtual_base);
    assert(arguments->physical_base == plan.physical_base);
    assert(arguments->memory_size == ARENA_SIZE);
    assert(arguments->actual_memory_size == ARENA_SIZE);
    assert(arguments->top_of_kernel_data == UINT64_C(0x80010000));
    assert(arguments->device_tree == UINT64_C(0x100008000));
    assert(arguments->device_tree_size == sizeof(opaque_adt));
    assert(strcmp(arguments->command_line, MO_RAM_COMMAND) == 0);
    const struct mo_video zero = {0};
    assert(memcmp(&arguments->video, &zero, sizeof(zero)) == 0);
    assert(memcmp(arena, code, sizeof(code)) == 0);
    assert(memcmp(arena + MO_PAGE, data, sizeof(data)) == 0);
    assert(memcmp(arena + 2 * MO_PAGE, opaque_adt, sizeof(opaque_adt)) == 0);
    callbacks++;
}

static void rejected(void)
{
    assert(mo_simulate(&plan, guarded + 16, ARENA_SIZE, entered, guarded + 16) != MO_OK);
    assert(memcmp(saved, guarded, sizeof(guarded)) == 0);
    assert(callbacks == 0);
    failures++;
}

int main(void)
{
    size_t index;
    reset_fixture();
    assert(mo_simulate(&plan, guarded + 16, ARENA_SIZE, entered, guarded + 16) == MO_OK);
    assert(callbacks == 1);
    for (index = 0; index < 16; index++) {
        assert(guarded[index] == 0xa5);
        assert(guarded[ARENA_SIZE + 16 + index] == 0xa5);
    }
    for (index = sizeof(code); index < MO_PAGE; index++)
        assert(guarded[16 + index] == 0);
    for (index = sizeof(data); index < MO_PAGE; index++)
        assert(guarded[16 + MO_PAGE + index] == 0);
    for (index = 0x10000; index < ARENA_SIZE; index++)
        assert(guarded[16 + index] == 0xa5);

    reset_fixture(); plan.segment_count = 17; rejected();
    reset_fixture(); plan.bank_count = 0; rejected();
    reset_fixture(); plan.physical_base = UINT64_MAX - MO_PAGE + 1; rejected();
    reset_fixture(); plan.memory_size = 0; rejected();
    reset_fixture(); plan.memory_size = MO_PAGE; rejected();
    reset_fixture(); plan.virtual_base++; rejected();
    reset_fixture(); banks[0].size = MO_PAGE; rejected();
    reset_fixture(); banks[1] = banks[0]; plan.bank_count = 2; rejected();
    reset_fixture(); excluded[0].base = plan.physical_base; rejected();
    reset_fixture(); excluded[0].base = plan.physical_base + MO_PAGE - 1; rejected();
    reset_fixture(); excluded[0].base = plan.physical_base + 2 * MO_PAGE; rejected();
    reset_fixture(); excluded[0].base = plan.physical_base + 3 * MO_PAGE; rejected();
    reset_fixture(); excluded[0].base = plan.physical_base + 5 * MO_PAGE; rejected();
    reset_fixture(); excluded[0].base = UINT64_MAX; rejected();
    reset_fixture(); segments[1].virtual_address = segments[0].virtual_address; rejected();
    reset_fixture(); segments[1].size = UINT64_MAX; rejected();
    reset_fixture(); segments[1].virtual_address = UINT64_C(0x100020000); rejected();
    reset_fixture(); segments[1].data_size = MO_PAGE + 1; rejected();
    reset_fixture(); segments[1].data = NULL; rejected();
    reset_fixture(); plan.entry += sizeof(code); rejected();
    reset_fixture(); plan.entry++; rejected();
    reset_fixture(); segments[0].executable = 0; rejected();
    reset_fixture(); segments[0].data_size = 2; rejected();
    reset_fixture(); segments[0].data = guarded + 16; rejected();
    reset_fixture(); segments[1].data = guarded + 16; rejected();
    reset_fixture(); plan.device_tree = guarded + 16; rejected();
    reset_fixture(); plan.device_tree_size = 1024 * 1024 + 1; rejected();
    reset_fixture(); plan.command_line = "rd=ufsroot0"; rejected();
    reset_fixture(); plan.command_line = "debug=0xc"; rejected();
    reset_fixture();
    assert(mo_simulate(&plan, guarded + 16, MO_PAGE, entered, guarded + 16) == MO_BAD_ARENA);
    assert(memcmp(saved, guarded, sizeof(guarded)) == 0);
    failures++;
    reset_fixture();
    plan.virtual_base = UINT64_C(0xfffffffffe000000);
    plan.memory_size = UINT64_C(0x4000000);
    banks[0].size = plan.memory_size;
    plan.excluded_count = 0;
    segments[0].virtual_address = plan.virtual_base;
    segments[1].virtual_address = plan.virtual_base + MO_PAGE;
    plan.entry = plan.virtual_base;
    struct mo_layout layout;
    assert(mo_validate(&plan, &layout) == MO_OVERFLOW);
    assert(memcmp(saved, guarded, sizeof(guarded)) == 0);
    failures++;
    printf("PASS: synthetic headless handoff, BSS, canaries, %u rejection controls without writes\n", failures);
    return 0;
}
