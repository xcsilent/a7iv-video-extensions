#include <jni.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "sqfs_core.h"

JNIEXPORT jobjectArray JNICALL
Java_com_a7iv_usbtool_core_SquashFsNative_nativeReadFiles(
    JNIEnv *env,
    jobject thiz,
    jstring jInitrdPath,
    jobjectArray jPaths
) {
    (void)thiz;
    if (!jInitrdPath || !jPaths) return NULL;

    const char *initrdPath = (*env)->GetStringUTFChars(env, jInitrdPath, NULL);
    if (!initrdPath) return NULL;

    jsize count = (*env)->GetArrayLength(env, jPaths);
    if (count < 0) {
        (*env)->ReleaseStringUTFChars(env, jInitrdPath, initrdPath);
        return NULL;
    }
    jclass byteArrClass = (*env)->FindClass(env, "[B");
    if (!byteArrClass) {
        (*env)->ReleaseStringUTFChars(env, jInitrdPath, initrdPath);
        return NULL;
    }
    jobjectArray result = (*env)->NewObjectArray(env, count, byteArrClass, NULL);
    (*env)->DeleteLocalRef(env, byteArrClass);
    if (!result) {
        (*env)->ReleaseStringUTFChars(env, jInitrdPath, initrdPath);
        return NULL;
    }

    size_t n = (size_t)count;
    if (n == 0) {
        (*env)->ReleaseStringUTFChars(env, jInitrdPath, initrdPath);
        return result;
    }

    const char **paths = (const char **)calloc(n, sizeof(char *));
    jstring *jStrRefs = (jstring *)calloc(n, sizeof(jstring));
    uint8_t **bufs = (uint8_t **)calloc(n, sizeof(uint8_t *));
    size_t *lens = (size_t *)calloc(n, sizeof(size_t));
    if (!paths || !jStrRefs || !bufs || !lens) {
        free(paths); free(jStrRefs); free(bufs); free(lens);
        (*env)->ReleaseStringUTFChars(env, jInitrdPath, initrdPath);
        return NULL;
    }

    int ok = 1;
    for (jsize i = 0; i < count; i++) {
        jStrRefs[i] = (jstring)(*env)->GetObjectArrayElement(env, jPaths, i);
        if ((*env)->ExceptionCheck(env)) { ok = 0; break; }
        if (jStrRefs[i]) {
            paths[i] = (*env)->GetStringUTFChars(env, jStrRefs[i], NULL);
            if (!paths[i]) { ok = 0; break; }
        }
    }

    char err[256] = {0};
    if (ok) {
        int rc = a7iv_sqfs_read_files(initrdPath, paths, n, bufs, lens, err, sizeof(err));
        if (rc != 0) {
            ok = 0;
        }
    }

    for (jsize i = 0; i < count; i++) {
        if (ok && bufs[i] != NULL && lens[i] <= (size_t)0x7FFFFFFF) {
            jbyteArray arr = (*env)->NewByteArray(env, (jsize)lens[i]);
            if (arr) {
                (*env)->SetByteArrayRegion(env, arr, 0, (jsize)lens[i], (const jbyte *)bufs[i]);
                (*env)->SetObjectArrayElement(env, result, i, arr);
                (*env)->DeleteLocalRef(env, arr);
            } else {
                ok = 0;
            }
        }
        free(bufs[i]);
        if (paths[i] && jStrRefs[i]) {
            (*env)->ReleaseStringUTFChars(env, jStrRefs[i], paths[i]);
        }
        if (jStrRefs[i]) {
            (*env)->DeleteLocalRef(env, jStrRefs[i]);
        }
    }

    free(paths);
    free(jStrRefs);
    free(bufs);
    free(lens);
    (*env)->ReleaseStringUTFChars(env, jInitrdPath, initrdPath);
    return ok ? result : NULL;
}

JNIEXPORT jstring JNICALL
Java_com_a7iv_usbtool_core_SquashFsNative_nativePatchInitrd(
    JNIEnv *env,
    jobject thiz,
    jstring jSrcPath,
    jstring jDstPath,
    jobjectArray jReplacePaths,
    jobjectArray jReplaceData
) {
    (void)thiz;
    if (!jSrcPath || !jDstPath || !jReplacePaths || !jReplaceData) {
        return (*env)->NewStringUTF(env, "null JNI argument to nativePatchInitrd");
    }

    const char *srcPath = (*env)->GetStringUTFChars(env, jSrcPath, NULL);
    const char *dstPath = (*env)->GetStringUTFChars(env, jDstPath, NULL);
    if (!srcPath || !dstPath) {
        if (srcPath) (*env)->ReleaseStringUTFChars(env, jSrcPath, srcPath);
        if (dstPath) (*env)->ReleaseStringUTFChars(env, jDstPath, dstPath);
        return (*env)->NewStringUTF(env, "failed to extract src/dst path string");
    }

    jsize count = (*env)->GetArrayLength(env, jReplacePaths);
    jsize dataCount = (*env)->GetArrayLength(env, jReplaceData);
    if (count < 0 || count != dataCount) {
        (*env)->ReleaseStringUTFChars(env, jSrcPath, srcPath);
        (*env)->ReleaseStringUTFChars(env, jDstPath, dstPath);
        return (*env)->NewStringUTF(env, "replacePaths and replaceData length mismatch");
    }

    size_t alloc_n = (size_t)(count ? count : 1);
    const char **paths = (const char **)calloc(alloc_n, sizeof(char *));
    const uint8_t **dataPtrs = (const uint8_t **)calloc(alloc_n, sizeof(uint8_t *));
    size_t *lens = (size_t *)calloc(alloc_n, sizeof(size_t));
    jstring *jStrRefs = (jstring *)calloc(alloc_n, sizeof(jstring));
    jbyteArray *jArrRefs = (jbyteArray *)calloc(alloc_n, sizeof(jbyteArray));

    char err[512] = {0};
    int rc = -1;

    if (!paths || !dataPtrs || !lens || !jStrRefs || !jArrRefs) {
        snprintf(err, sizeof(err), "out of memory in nativePatchInitrd");
    } else {
        int extract_ok = 1;
        for (jsize i = 0; i < count; i++) {
            jStrRefs[i] = (jstring)(*env)->GetObjectArrayElement(env, jReplacePaths, i);
            jArrRefs[i] = (jbyteArray)(*env)->GetObjectArrayElement(env, jReplaceData, i);
            if ((*env)->ExceptionCheck(env) || !jStrRefs[i] || !jArrRefs[i]) {
                snprintf(err, sizeof(err), "null replacement entry at index %d", (int)i);
                extract_ok = 0;
                break;
            }
            paths[i] = (*env)->GetStringUTFChars(env, jStrRefs[i], NULL);
            jsize blen = (*env)->GetArrayLength(env, jArrRefs[i]);
            if (!paths[i] || blen < 0) {
                snprintf(err, sizeof(err), "invalid replacement string/length at index %d", (int)i);
                extract_ok = 0;
                break;
            }
            lens[i] = (size_t)blen;
            dataPtrs[i] = (const uint8_t *)(*env)->GetByteArrayElements(env, jArrRefs[i], NULL);
            if (!dataPtrs[i]) {
                snprintf(err, sizeof(err), "failed to pin replacement bytes at index %d", (int)i);
                extract_ok = 0;
                break;
            }
        }
        if (extract_ok) {
            rc = a7iv_sqfs_patch_initrd(srcPath, dstPath, paths, dataPtrs, lens, (size_t)count, err, sizeof(err));
        }
    }

    if (jArrRefs && dataPtrs) {
        for (jsize i = 0; i < count; i++) {
            if (jArrRefs[i] && dataPtrs[i]) {
                (*env)->ReleaseByteArrayElements(env, jArrRefs[i], (jbyte *)dataPtrs[i], JNI_ABORT);
            }
            if (jArrRefs[i]) (*env)->DeleteLocalRef(env, jArrRefs[i]);
        }
    }
    if (jStrRefs && paths) {
        for (jsize i = 0; i < count; i++) {
            if (jStrRefs[i] && paths[i]) {
                (*env)->ReleaseStringUTFChars(env, jStrRefs[i], paths[i]);
            }
            if (jStrRefs[i]) (*env)->DeleteLocalRef(env, jStrRefs[i]);
        }
    }
    free(paths);
    free(dataPtrs);
    free(lens);
    free(jStrRefs);
    free(jArrRefs);
    (*env)->ReleaseStringUTFChars(env, jSrcPath, srcPath);
    (*env)->ReleaseStringUTFChars(env, jDstPath, dstPath);

    return (rc == 0) ? NULL : (*env)->NewStringUTF(env, err[0] ? err : "unknown squashfs error");
}
