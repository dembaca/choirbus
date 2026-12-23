#!/usr/bin/env bash
# The symbols the shell scripts show or strip, as named constants: the one
# shell file that knows the characters (the Python side has symbols.py).
# UTF-8 bytes as octal escapes, so this file holds no emoji and works in bash 3.2.
# shellcheck disable=SC2034  # sourced by choirbus-lib.sh; the callers use them

CB_CROWN=$'\360\237\221\221'  # crown
CB_INBOX=$'\360\237\223\250'  # incoming envelope
CB_SIGNOFF=$'\342\234\213'  # raised hand
CB_ANSWER=$'\360\237\222\254'  # speech balloon
CB_LISTENING=$'\360\237\221\202'  # ear
CB_UPDATE=$'\342\254\206'  # up arrow
# The status line (RT-6.10 step 3, choirbus-statusline.sh)
CB_DOT_ON=$'\342\227\217'  # black circle: on the bus
CB_DOT_CONNECTING=$'\342\227\220'  # circle with left half black: connecting
CB_DOT_OFF=$'\342\227\213'  # white circle: off the bus
CB_AGENTS=$'\360\237\221\245'  # busts in silhouette: the other agents of the home
CB_MAIL=$'\342\234\211'  # envelope: what waits in the inbox
CB_ASK_HAND=$'\360\237\231\213'  # person raising hand: own asks waiting on a human
CB_LAST_POST=$'\342\206\223'  # down arrow: the age of the last post in the home
CB_ARROW=$'\342\206\222'  # right arrow: what fixes it
CB_KEY=$'\360\237\224\221'  # key: a login approval waits for the person (#1260)
