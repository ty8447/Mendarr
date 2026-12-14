// Which language is being spoken? Reads 16 kHz mono 16-bit sound from standard input, in sections of 30 seconds, and writes
// one line of JSON per section: how likely it is that nobody speaks, and how likely each language is. Opens nothing but the model.
#include "ggml-backend.h"
#include "whisper.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <vector>

static const size_t SECTION = 30 * WHISPER_SAMPLE_RATE;

int main(int argc, char ** argv) {
    if (argc != 4) return fprintf(stderr, "usage: listen MODEL BACKENDS THREADS < sound\n"), 2;
    const int threads = std::max(1, std::min(16, atoi(argv[3])));
    whisper_log_set([](ggml_log_level, const char *, void *) {}, nullptr);
    ggml_backend_load_all_from_path(argv[2]);  // picks the code that suits this processor
    auto params = whisper_context_default_params();
    params.use_gpu = false;
    whisper_context * ctx = whisper_init_from_file_with_params(argv[1], params);
    if (!ctx) return fprintf(stderr, "the speech model could not be loaded\n"), 1;

    std::vector<int16_t> raw(SECTION);
    std::vector<float> sound(SECTION), languages(whisper_lang_max_id() + 1);
    for (size_t n; (n = fread(raw.data(), sizeof(int16_t), SECTION, stdin)) > 0;) {
        std::fill(sound.begin(), sound.end(), 0.0f);
        for (size_t i = 0; i < n; i++) sound[i] = raw[i] / 32768.0f;
        if (whisper_pcm_to_mel(ctx, sound.data(), SECTION, threads) != 0 || whisper_lang_auto_detect(ctx, 0, threads, languages.data()) < 0)
            return fprintf(stderr, "the sound could not be judged\n"), 1;
        // The same step also says how likely it is that there is no speech.
        const float * logits = whisper_get_logits(ctx);
        const int size = whisper_n_vocab(ctx);
        const float top = *std::max_element(logits, logits + size);
        double sum = 0;
        for (int i = 0; i < size; i++) sum += std::exp(logits[i] - top);
        printf("{\"silent\":%.4f,\"languages\":{", std::exp(logits[whisper_token_nosp(ctx)] - top) / sum);
        bool first = true;
        for (size_t i = 0; i < languages.size(); i++) {
            if (!(languages[i] >= 0.005f)) continue;
            printf("%s\"%s\":%.4f", first ? "" : ",", whisper_lang_str((int) i), languages[i]);
            first = false;
        }
        puts("}}");
        fflush(stdout);
    }
    whisper_free(ctx);
    return 0;
}
