/*
  heatcut_job.c - reads and checks HeatCut's cutting jobs, see heatcut_job.h

  Copyright (c) 2026 the HeatCut authors
  GNU General Public License, version 3 or later, see heatcut_job.h
*/

#include "heatcut_job.h"

#include <math.h>
#include <string.h>

// Positions are stored with 32 bits, so 2000.0001 mm comes back up to 0.00006 mm off. A step of
// the motors is 0.0025 mm or more.
#define TOLERANCE 0.0002
#define POWER_TOLERANCE 0.001

enum { X_, Y_, Z_, A_, F_, S_, P_, N_, LETTERS };
static const char letters[] = "XYZAFSPN";
static const char axes[] = "XYZA";
#define HAS(line, letter) ((line)->words & (1u << (letter)))
#define AXIS_WORDS 0x0Fu

enum {
    G0 = 1 << 0, G1 = 1 << 1, G4 = 1 << 2, G21 = 1 << 3, G90 = 1 << 4, G91 = 1 << 5, G92 = 1 << 6,
    G92_1 = 1 << 7, G93 = 1 << 8, G94 = 1 << 9, M2 = 1 << 10, M3 = 1 << 11, M5 = 1 << 12, M30 = 1 << 13,
    BAD_LINE = 1 << 15          // the other bits then hold the error, words the character
};
#define M_CODES (M2|M3|M5|M30)

static const struct { char letter; double value; uint16_t bit; } codes[] = {
    { 'G', 0.0, G0 }, { 'G', 1.0, G1 }, { 'G', 4.0, G4 }, { 'G', 21.0, G21 }, { 'G', 90.0, G90 },
    { 'G', 91.0, G91 }, { 'G', 92.0, G92 }, { 'G', 92.1, G92_1 }, { 'G', 93.0, G93 }, { 'G', 94.0, G94 },
    { 'M', 2.0, M2 }, { 'M', 3.0, M3 }, { 'M', 5.0, M5 }, { 'M', 30.0, M30 }
};
static const uint16_t groups[] = { G0|G1|G4|G92|G92_1, G90|G91, G93|G94, M_CODES };

static bool more_than_one (uint16_t bits)
{
    return bits & (bits - 1);
}

// --- Texts ---

static void say (char *message, const char *text)
{
    strncpy(message, text, HC_MESSAGE - 1);
    message[HC_MESSAGE - 1] = '\0';
}

static void say_letter (char *message, const char *before, char letter, const char *after)
{
    size_t length;

    say(message, before);
    length = strlen(message);
    if(length + 1 < HC_MESSAGE) {
        message[length] = letter;
        message[length + 1] = '\0';
        strncat(message, after, HC_MESSAGE - 1 - strlen(message));
    }
}

// --- Words ---

// Next word of a line. Returns 1 for a word, 0 at the end, -1 if it cannot be read.
static int next_word (const char **text, char *letter, double *value)
{
    const char *c = *text;
    double number = 0.0, scale = 1.0;
    bool negative = false, digits = false;

    while(true) {
        while(*c == ' ' || *c == '\t' || *c == '\r')
            c++;
        if(*c != '(')
            break;
        do {                    // a comment ends at the first ")" and may not hold another "("
            c++;
        } while(*c && *c != ')' && *c != '(');
        if(*c++ != ')')
            return -1;
    }
    if(*c == '\0' || *c == ';')
        return 0;

    *letter = *c >= 'a' && *c <= 'z' ? *c - 'a' + 'A' : *c;
    if(*letter < 'A' || *letter > 'Z')
        return -1;
    c++;
    while(*c == ' ' || *c == '\t')
        c++;
    if(*c == '+' || *c == '-')
        negative = *c++ == '-';
    for(; *c >= '0' && *c <= '9'; c++, digits = true)
        number = number * 10.0 + (*c - '0');
    if(*c == '.')
        for(c++; *c >= '0' && *c <= '9'; c++, digits = true) {
            number = number * 10.0 + (*c - '0');
            scale *= 10.0;
        }
    if(!digits || !isfinite(number) || !isfinite(scale))
        return -1;

    *value = negative ? -number / scale : number / scale;
    *text = c;

    return 1;
}

static uint16_t bad_line (hc_line_t *line, hc_error_t error, char what)
{
    line->words = (uint8_t)what;

    return line->codes = BAD_LINE | error;
}

static void parse_line (const char *text, hc_line_t *line)
{
    char letter;
    double value;
    int found;
    const char *place;
    uint_fast8_t i;
    // The whole line must be readable before its words are judged.
    const char *check = text;

    line->codes = line->words = 0;

    if(strlen(text) > HC_MAX_LINE) {
        bad_line(line, HC_MALFORMED, 0);
        return;
    }
    for(; *check; check++)
        if((unsigned char)*check > 126) {
            bad_line(line, HC_MALFORMED, 0);
            return;
        }

    for(check = text; *check == ' ' || *check == '\t' || *check == '\r'; check++);
    if(*check == '%') {
        for(check++; *check == ' ' || *check == '\t' || *check == '\r'; check++);
        if(*check)
            bad_line(line, HC_MALFORMED, 0);
        return;
    }

    for(check = text; (found = next_word(&check, &letter, &value)) > 0;);
    if(found < 0) {
        bad_line(line, HC_MALFORMED, 0);
        return;
    }

    while(next_word(&text, &letter, &value) > 0) {
        if(letter == 'G' || letter == 'M') {
            for(i = 0; i < sizeof(codes) / sizeof(codes[0]); i++)
                if(codes[i].letter == letter && codes[i].value == value)
                    break;
            if(i == sizeof(codes) / sizeof(codes[0])) {
                bad_line(line, HC_UNSUPPORTED, letter);
                return;
            }
            if(letter == 'M' && (line->codes & M_CODES)) {
                bad_line(line, HC_MALFORMED, 0);
                return;
            }
            line->codes |= codes[i].bit;
        } else if((place = strchr(letters, letter))) {
            i = place - letters;
            if(HAS(line, i)) {
                bad_line(line, HC_MALFORMED, letter);
                return;
            }
            line->words |= 1u << i;
            line->value[i] = value;
        } else {
            bad_line(line, HC_UNSUPPORTED, letter);
            return;
        }
    }

    for(i = 0; i < sizeof(groups) / sizeof(groups[0]); i++)
        if(more_than_one(line->codes & groups[i])) {
            bad_line(line, HC_MALFORMED, 0);
            return;
        }
}

// --- Store: 4 bytes for each line and 4 for each value. Line numbers (N) are dropped. ---

void hc_store_clear (hc_store_t *store)
{
    store->used = 0;
    store->lines = 0;
    store->overflow = false;
}

void hc_store_line (hc_store_t *store, const char *text)
{
    hc_line_t line;
    uint8_t packed[4 + 4 * LETTERS];
    size_t length = 4;
    float value;
    uint_fast8_t i;

    parse_line(text, &line);
    if(!(line.codes & BAD_LINE)) {
        line.words &= ~(1u << N_);
        for(i = 0; i < N_; i++)
            if(HAS(&line, i)) {
                value = (float)line.value[i];
                memcpy(packed + length, &value, 4);
                length += 4;
            }
    }
    memcpy(packed, &line.codes, 2);
    memcpy(packed + 2, &line.words, 2);

    store->lines++;
    if(store->overflow || store->used + length > store->size)
        store->overflow = true;
    else {
        memcpy(store->data + store->used, packed, length);
        store->used += length;
    }
}

static bool load_line (const hc_store_t *store, size_t *at, hc_line_t *line)
{
    float value;
    uint_fast8_t i;

    if(*at >= store->used)
        return false;

    memcpy(&line->codes, store->data + *at, 2);
    memcpy(&line->words, store->data + *at + 2, 2);
    *at += 4;
    if(!(line->codes & BAD_LINE))
        for(i = 0; i < N_; i++)
            if(HAS(line, i)) {
                memcpy(&value, store->data + *at, 4);
                line->value[i] = value;
                *at += 4;
            }

    return true;
}

// --- Limits ---

hc_error_t hc_check_power (const hc_limits_t *limits, double power, char message[HC_MESSAGE])
{
    if(power >= 0.0 && power <= limits->max_power + POWER_TOLERANCE)
        return HC_OK;

    say(message, "heater power is above the limit or negative");

    return HC_OUT_OF_RANGE;
}

hc_error_t hc_check_target (const hc_limits_t *limits, const double target[HC_AXES], char message[HC_MESSAGE])
{
    uint_fast8_t i;
    double along = target[X_] - target[A_], up = target[Z_] - target[Y_], span = limits->span;

    for(i = 0; i < HC_AXES; i++)
        if(!(target[i] >= -TOLERANCE && target[i] <= limits->travel[i] + TOLERANCE)) {
            say_letter(message, "", letters[i], " would leave its travel");
            return HC_OUT_OF_LIMITS;
        }

    // The path between two allowed points is allowed as well: the length is a convex function.
    if(!(sqrt(span * span + along * along + up * up) - span <= limits->max_extension + TOLERANCE)) {
        say(message, "the towers would be too far apart for the wire");
        return HC_OUT_OF_LIMITS;
    }

    return HC_OK;
}

// --- Reader ---

void hc_reader_init (hc_reader_t *reader, const hc_limits_t *limits, const hc_store_t *store, const double start[HC_AXES])
{
    memset(reader, 0, sizeof(hc_reader_t));
    reader->limits = limits;
    reader->store = store;
    reader->feed = NAN;
    memcpy(reader->position, start, sizeof(reader->position));
}

static hc_kind_t failed (hc_item_t *item, hc_error_t error)
{
    item->error = error;

    return item->kind = HC_ERROR;
}

static hc_kind_t failed_with (hc_item_t *item, hc_error_t error, const char *text)
{
    say(item->message, text);

    return failed(item, error);
}

static hc_kind_t report_bad_line (const hc_line_t *line, hc_item_t *item)
{
    char what = (char)line->words;
    hc_error_t error = (hc_error_t)(line->codes & ~BAD_LINE);

    if(what == 0)
        say(item->message, "cannot be read");
    else if(error == HC_MALFORMED)
        say_letter(item->message, "", what, " is given twice");
    else if(what == 'G' || what == 'M')
        say_letter(item->message, "this ", what, " code is not supported");
    else
        say_letter(item->message, "the word ", what, " is not supported");

    return failed(item, error);
}

static hc_kind_t read_dwell (hc_reader_t *reader, const hc_line_t *line, hc_item_t *item)
{
    if(!HAS(line, P_) || (line->words & AXIS_WORDS))
        return failed_with(item, HC_MALFORMED, "G4 needs P and no axes");
    if(line->value[P_] < 0.0)
        return failed_with(item, HC_OUT_OF_RANGE, "G4 needs a positive time");
    if(item->power > 0.0f && reader->has_cut && line->value[P_] > reader->limits->max_stationary_hot + 1e-4)
        return failed_with(item, HC_OUT_OF_RANGE, "the hot wire would stand still for too long");
    item->duration = (float)line->value[P_];

    return item->kind = HC_DWELL;
}

static hc_kind_t read_move (hc_reader_t *reader, const hc_line_t *line, hc_item_t *item)
{
    double distance, length = 0.0, feed;
    hc_error_t error;
    uint_fast8_t i;

    memcpy(item->target, reader->position, sizeof(item->target));
    for(i = 0; i < HC_AXES; i++)
        if(HAS(line, i)) {
            item->target[i] = line->value[i] + (reader->relative ? reader->position[i] : reader->offset[i]);
            distance = item->target[i] - reader->position[i];
            length += distance * distance;
        }

    if((error = hc_check_target(reader->limits, item->target, item->message)))
        return failed(item, error);

    item->rapid = !reader->linear;
    if(reader->linear) {
        feed = reader->inverse_time ? (HAS(line, F_) ? line->value[F_] : NAN) : reader->feed;
        if(isnan(feed))
            return failed_with(item, HC_FEED_MISSING, "G1 needs a feed (F)");
        if(feed <= 0.0)
            return failed_with(item, HC_OUT_OF_RANGE, "the feed must be above 0");
        item->inverse_time = reader->inverse_time;
        item->feed = (float)feed;
        reader->has_cut = true;
    }
    memcpy(reader->position, item->target, sizeof(item->target));

    return item->kind = length > 1e-18 ? HC_MOVE : HC_NOTHING;
}

// Everything one line asks for.
hc_kind_t hc_next (hc_reader_t *reader, hc_item_t *item)
{
    hc_line_t line;
    hc_error_t error;
    uint_fast8_t i;

    item->kind = HC_NOTHING;
    item->error = HC_OK;
    item->set_heater = item->rapid = item->inverse_time = false;
    item->message[0] = '\0';

    if(!load_line(reader->store, &reader->at, &line))
        return item->kind = HC_END;
    item->line = ++reader->line;
    if(line.codes & BAD_LINE)
        return report_bad_line(&line, item);

    if(line.codes & (G0|G1))
        reader->linear = line.codes & G1;
    if(line.codes & (G90|G91))
        reader->relative = line.codes & G91;
    if(line.codes & (G93|G94)) {
        if(reader->inverse_time != !!(line.codes & G93))
            reader->feed = NAN;
        reader->inverse_time = line.codes & G93;
    }
    if(!reader->inverse_time && HAS(&line, F_))
        reader->feed = line.value[F_];

    if(HAS(&line, S_)) {
        if((error = hc_check_power(reader->limits, line.value[S_], item->message)))
            return failed(item, error);
        reader->power_word = line.value[S_];
    }
    if((line.codes & M_CODES) && (line.words & AXIS_WORDS))
        return failed_with(item, HC_MALFORMED, "M codes need a line of their own");
    if(HAS(&line, P_) && !(line.codes & G4))
        return failed_with(item, HC_MALFORMED, "P is only allowed with G4");

    if(line.codes & (M2|M30))
        return item->kind = HC_END;
    if(line.codes & (M3|M5)) {
        reader->heater_on = line.codes & M3;
        item->set_heater = true;
    }
    item->power = reader->heater_on ? (float)reader->power_word : 0.0f;

    if(line.codes & G4)
        return read_dwell(reader, &line, item);
    if(line.codes & G92) {
        if(!(line.words & AXIS_WORDS))
            return failed_with(item, HC_MALFORMED, "G92 needs an axis");
        for(i = 0; i < HC_AXES; i++)
            if(HAS(&line, i))
                reader->offset[i] = reader->position[i] - line.value[i];
        return HC_NOTHING;
    }
    if(line.codes & G92_1) {
        if(line.words & AXIS_WORDS)
            return failed_with(item, HC_MALFORMED, "G92.1 takes no axes");
        memset(reader->offset, 0, sizeof(reader->offset));
        return HC_NOTHING;
    }
    if(line.words & AXIS_WORDS)
        return read_move(reader, &line, item);
    if(HAS(&line, S_) && reader->heater_on)
        item->set_heater = true;

    return HC_NOTHING;
}

hc_kind_t hc_check (const hc_limits_t *limits, const hc_store_t *store, const double start[HC_AXES], hc_item_t *item)
{
    hc_reader_t reader;
    hc_kind_t kind;

    hc_reader_init(&reader, limits, store, start);
    do {
        kind = hc_next(&reader, item);
    } while(kind != HC_END && kind != HC_ERROR);

    return kind;
}

// --- Lines outside of jobs ---

hc_error_t hc_read_jog (const hc_limits_t *limits, const char *text, const double start[HC_AXES], hc_jog_t *jog, char message[HC_MESSAGE])
{
    bool relative = false, feed_given = false;
    double value, feed = 0.0, distance[HC_AXES] = {0}, length = 0.0;
    uint_fast8_t given = 0, i;
    char letter;
    const char *place, *check;
    int found;
    hc_error_t error;

    for(check = text; (found = next_word(&check, &letter, &value)) > 0;);
    if(found < 0) {
        say(message, "the jog cannot be read");
        return HC_MALFORMED;
    }

    while(next_word(&text, &letter, &value) > 0) {
        if(letter == 'G' && (value == 21.0 || value == 90.0 || value == 91.0)) {
            if(value != 21.0)
                relative = value == 91.0;
        } else if(letter == 'F') {
            feed = value;
            feed_given = true;
        } else if((place = strchr(axes, letter)) && !(given & (1u << (place - axes)))) {
            i = place - axes;
            given |= 1u << i;
            distance[i] = value;
        } else {
            say_letter(message, "", letter, " is not allowed in a jog");
            return HC_MALFORMED;
        }
    }
    if(!feed_given) {
        say(message, "a jog needs a feed (F)");
        return HC_FEED_MISSING;
    }
    if(feed <= 0.0) {
        say(message, "the feed must be above 0");
        return HC_OUT_OF_RANGE;
    }

    for(i = 0; i < HC_AXES; i++) {
        jog->target[i] = start[i];
        if(given & (1u << i)) {
            jog->target[i] = distance[i] + (relative ? start[i] : 0.0);
            length += (jog->target[i] - start[i]) * (jog->target[i] - start[i]);
        }
    }
    if(limits->homed) {
        if((error = hc_check_target(limits, jog->target, message)))
            return error;
    // Both towers moving together cannot stretch the wire, wherever they are. X and A are the
    // horizontal axes, Y and Z the vertical ones.
    } else if(!relative || fabs(distance[0] - distance[3]) > 1e-9 || fabs(distance[1] - distance[2]) > 1e-9) {
        say(message, "home the machine first");
        return HC_HOMING_REQUIRED;
    }
    jog->feed = (float)feed;
    jog->moves = length > 1e-18;

    return HC_OK;
}

hc_error_t hc_read_heater (const char *text, float *power, char message[HC_MESSAGE])
{
    hc_line_t line;

    parse_line(text, &line);
    if(line.codes & BAD_LINE) {
        if((line.codes & ~BAD_LINE) == HC_MALFORMED && line.words == 0) {
            say(message, "the line cannot be read");
            return HC_MALFORMED;
        }
    } else if(line.codes == M5 && line.words == 0) {
        *power = 0.0f;
        return HC_OK;
    } else if(line.codes == M3 && line.words == 1u << S_) {
        *power = (float)line.value[S_];
        return HC_OK;
    }
    say(message, "motion needs $J= or an uploaded job");

    return HC_DIRECT_GCODE;
}

uint32_t hc_crc32 (uint32_t crc, const char *data, size_t length)
{
    uint_fast8_t bit;

    crc = ~crc;
    while(length--) {
        crc ^= (uint8_t)*data++;
        for(bit = 0; bit < 8; bit++)
            crc = (crc >> 1) ^ (0xEDB88320u & -(crc & 1u));
    }

    return ~crc;
}
