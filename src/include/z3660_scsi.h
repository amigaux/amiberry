#ifndef UAE_Z3660_SCSI_H
#define UAE_Z3660_SCSI_H

#ifdef WITH_Z3660

extern bool z3660_scsi_init(struct autoconfig_info *aci);
extern void z3660_add_scsi_unit(int ch, struct uaedev_config_info *ci, struct romconfig *rc);

#endif /* WITH_Z3660 */

#endif /* UAE_Z3660_SCSI_H */
