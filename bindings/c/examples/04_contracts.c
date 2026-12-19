/* avui_c embedding example 04 of 05: memory, string, and error
 * contracts (AVUI-ABI-004/006/007/008).
 *
 * Exercises the avui_alloc/avui_free pairing, the embedded-NUL
 * application-id round trip (byte equality over the length, extra NUL
 * terminator), the structured rejection of invalid UTF-8
 * ("abi.invalid_utf8", never truncated or sanitized), and the owned
 * error copy: avui_error_copy round-trips code/category/causes and
 * avui_error_free_contents + avui_error_clear leave clean storage. */
#include <stdio.h>
#include <string.h>

#include <avui/c/avui_c.h>

static int failures = 0;

#define CHECK(cond)                                              \
    do {                                                         \
        if (!(cond)) {                                           \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__,        \
                    __LINE__, #cond);                            \
            ++failures;                                          \
        }                                                        \
    } while (0)

int main(void)
{
    avui_error_t err = AVUI_ERROR_INIT;
    avui_error_t owned = AVUI_ERROR_INIT;

    puts("avui contracts");

    /* (a) allocator pairing: a 64-byte block writes and reads back. */
    {
        unsigned char* block = (unsigned char*)avui_alloc(64);
        int bytes_ok = 1;
        CHECK(block != NULL);
        for (int i = 0; i < 64; ++i) {
            block[i] = (unsigned char)(i * 37 + 11);
        }
        for (int i = 0; i < 64; ++i) {
            if (block[i] != (unsigned char)(i * 37 + 11)) {
                bytes_ok = 0;
            }
        }
        CHECK(bytes_ok);
        avui_free(block);
        CHECK(avui_alloc(0) == NULL);
        puts("alloc ok pairing 64");
    }

    /* (b) an embedded NUL in the application id survives the round trip. */
    {
        static const char embedded[] = {
            'a',  'v',  'u',  'i',  '-',  'e',  'x',  'a',  'm',
            'p',  'l',  'e',  's',  '\0', 'c',  'o',  'n',  't',
            'r',  'a',  'c',  't',  's',  '-',  'p',  'r',  'o',  'b',
            'e'};
        avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
        avui_runtime_h rt = NULL;
        char* id = NULL;
        size_t id_len = 0;

        CHECK(sizeof(embedded) == 29);
        opts.app_id = embedded;
        opts.app_id_len = sizeof(embedded);
        CHECK(avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK);
        CHECK(avui_runtime_app_id_copy(rt, &id, &id_len, &err)
              == AVUI_STATUS_OK);
        CHECK(id != NULL);
        CHECK(id_len == 29);
        CHECK(memcmp(id, embedded, sizeof(embedded)) == 0);
        CHECK(id[id_len] == '\0');
        printf("utf8 ok embedded-nul roundtrip len=%zu\n", id_len);
        avui_free(id);
        avui_runtime_destroy(rt);
    }

    /* (c) invalid UTF-8 is rejected with the structured abi.invalid_utf8. */
    {
        static const char bad[] = {(char)0xFF};
        avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
        avui_runtime_h rt = NULL;

        opts.app_id = bad;
        opts.app_id_len = sizeof(bad);
        CHECK(avui_runtime_create(&opts, &rt, &err)
              == AVUI_STATUS_INVALID_ARGUMENT);
        CHECK(rt == NULL);
        CHECK(err.code != 0);
        CHECK(err.category == AVUI_ERROR_CATEGORY_RUNTIME);
        CHECK(err.code_string != NULL
              && err.code_string_len == sizeof("abi.invalid_utf8") - 1
              && memcmp(err.code_string, "abi.invalid_utf8",
                        err.code_string_len) == 0);
        puts("utf8 ok invalid rejected error=abi.invalid_utf8");
    }

    /* (d) the owned error copy round-trips against the borrowed
     * projection, then releases clean. No fallible call may intervene:
     * the borrowed projection aliases the thread's last-error store. */
    CHECK(avui_error_copy(&err, &owned) == AVUI_STATUS_OK);
    CHECK(owned.code == err.code);
    CHECK(owned.category == err.category);
    CHECK(owned.code_string != NULL && err.code_string != NULL);
    CHECK(owned.code_string_len == err.code_string_len);
    CHECK(memcmp(owned.code_string, err.code_string, err.code_string_len)
          == 0);
    CHECK(avui_error_cause_count(&owned) == avui_error_cause_count(&err));
    puts("error ok copy roundtrip");

    avui_error_free_contents(&owned);
    CHECK(owned.code == 0);
    CHECK(owned.message == NULL);
    CHECK(owned.code_string == NULL);
    CHECK(owned.internal_store == NULL);
    avui_error_clear(&err);
    CHECK(err.code == 0);
    puts("error ok cleared");

    if (failures != 0) {
        fprintf(stderr, "%d contracts check(s) failed\n", failures);
        return 1;
    }
    puts("contracts ok");
    return 0;
}
