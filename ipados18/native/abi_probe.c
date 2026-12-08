#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <mach/boolean.h>
#include <mach/vm_types.h>
#include <pexpert/arm64/boot.h>
#include "bootcore.h"

#define MO_ABI(own, upstream) _Static_assert(offsetof(struct mo_boot_args, own) == offsetof(boot_args, upstream), "boot argument ABI mismatch")

_Static_assert(sizeof(struct mo_boot_args) == sizeof(boot_args), "boot argument size mismatch");
_Static_assert(sizeof(struct mo_video) == sizeof(Boot_Video), "video argument size mismatch");
MO_ABI(revision, Revision);
MO_ABI(version, Version);
MO_ABI(virtual_base, virtBase);
MO_ABI(physical_base, physBase);
MO_ABI(memory_size, memSize);
MO_ABI(top_of_kernel_data, topOfKernelData);
MO_ABI(video, Video);
MO_ABI(machine_type, machineType);
MO_ABI(device_tree, deviceTreeP);
MO_ABI(device_tree_size, deviceTreeLength);
MO_ABI(command_line, CommandLine);
MO_ABI(boot_flags, bootFlags);
MO_ABI(actual_memory_size, memSizeActual);
