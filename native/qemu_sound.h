/*
 * The sound of the virtual machine in a thread of its own: see uwp-sound.c (native/qemu_sound.c)
 */
#ifndef HW_AUDIO_UWP_SOUND_H
#define HW_AUDIO_UWP_SOUND_H

typedef struct UwpSound UwpSound;

/* Gets the next bytes of the sound out of the memory of the guest.  Runs in the thread of the sound, without the lock
   of all devices.  False: there is nothing. */
typedef bool UwpSoundFetch(void *opaque, uint8_t *buf, uint32_t len);

bool uwp_sound_wanted(void);
UwpSound *uwp_sound_new(UwpSoundFetch *fetch, void *opaque);
void uwp_sound_format(UwpSound *s, int rate, int channels);
void uwp_sound_run(UwpSound *s, bool running);
void uwp_sound_volume(UwpSound *s, int left, int right);    /* 0 to 256 */
void uwp_sound_beep(void);
void uwp_sound_press(void);     /* the user has pressed a key or a button */

#endif
