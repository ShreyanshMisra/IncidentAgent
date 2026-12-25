/* Matches one Template Instance against the inputs from a system event. */
#include <stddef.h>
#include <string.h>

int matches(const char **criteria, size_t fields, const char **inputs, size_t supplied) {
    for (size_t i = 0; i < fields; i++) {
        if (strcmp(criteria[i], "*") == 0)
            continue; /* a wildcard never looks at the input */
        if (i >= supplied)
            return 0;
        if (strstr(inputs[i], criteria[i]) == NULL)
            return 0;
    }
    return 1;
}
