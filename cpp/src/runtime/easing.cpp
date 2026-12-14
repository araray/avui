#include <avui/runtime/easing.hpp>

#include <cmath>

namespace avui {

namespace {

// repr(math.pi): the same double the Python realization evaluates with.
constexpr double kPi = 3.141592653589793;

// easings.net canonical bounce curve; the in/out pair is built from it.
double out_bounce(double t) {
    constexpr double n1 = 7.5625;
    constexpr double d1 = 2.75;
    if (t < 1.0 / d1) {
        return n1 * t * t;
    }
    if (t < 2.0 / d1) {
        return n1 * (t - 1.5 / d1) * (t - 1.5 / d1) + 0.75;
    }
    if (t < 2.5 / d1) {
        return n1 * (t - 2.25 / d1) * (t - 2.25 / d1) + 0.9375;
    }
    return n1 * (t - 2.625 / d1) * (t - 2.625 / d1) + 0.984375;
}

double in_bounce(double t) {
    return 1.0 - out_bounce(1.0 - t);
}

// Each expression mirrors python/avui/runtime/easing.py operand for operand,
// so the shared corpus replays byte-identically (AVUI-RUN-045).
double evaluate(Easing easing, double t) {
    switch (easing) {
    case Easing::None:
        return 1.0;
    case Easing::Round:
        return t < 0.5 ? 0.0 : 1.0;
    case Easing::Linear:
        return t;
    case Easing::InSine:
        return 1.0 - std::cos((t * kPi) / 2.0);
    case Easing::InOutSine:
        return -(std::cos(kPi * t) - 1.0) / 2.0;
    case Easing::OutSine:
        return std::sin((t * kPi) / 2.0);
    case Easing::InQuad:
        return t * t;
    case Easing::InOutQuad:
        return t < 0.5 ? 2.0 * t * t
                       : 1.0 - std::pow(-2.0 * t + 2.0, 2.0) / 2.0;
    case Easing::OutQuad:
        return 1.0 - (1.0 - t) * (1.0 - t);
    case Easing::InCubic:
        return t * t * t;
    case Easing::InOutCubic:
        return t < 0.5 ? 4.0 * t * t * t
                       : 1.0 - std::pow(-2.0 * t + 2.0, 3.0) / 2.0;
    case Easing::OutCubic:
        return 1.0 - std::pow(1.0 - t, 3.0);
    case Easing::InQuart:
        return std::pow(t, 4.0);
    case Easing::InOutQuart:
        return t < 0.5 ? 8.0 * std::pow(t, 4.0)
                       : 1.0 - std::pow(-2.0 * t + 2.0, 4.0) / 2.0;
    case Easing::OutQuart:
        return 1.0 - std::pow(1.0 - t, 4.0);
    case Easing::InQuint:
        return std::pow(t, 5.0);
    case Easing::InOutQuint:
        return t < 0.5 ? 16.0 * std::pow(t, 5.0)
                       : 1.0 - std::pow(-2.0 * t + 2.0, 5.0) / 2.0;
    case Easing::OutQuint:
        return 1.0 - std::pow(1.0 - t, 5.0);
    case Easing::InExpo:
        return t == 0.0 ? 0.0 : std::pow(2.0, 10.0 * t - 10.0);
    case Easing::InOutExpo:
        if (t == 0.0) {
            return 0.0;
        }
        if (t == 1.0) {
            return 1.0;
        }
        return t < 0.5 ? std::pow(2.0, 20.0 * t - 10.0) / 2.0
                      : (2.0 - std::pow(2.0, -20.0 * t + 10.0)) / 2.0;
    case Easing::OutExpo:
        return t == 1.0 ? 1.0 : 1.0 - std::pow(2.0, -10.0 * t);
    case Easing::InCirc:
        return 1.0 - std::sqrt(1.0 - std::pow(t, 2.0));
    case Easing::InOutCirc:
        return t < 0.5
            ? (1.0 - std::sqrt(1.0 - std::pow(2.0 * t, 2.0))) / 2.0
            : (std::sqrt(1.0 - std::pow(-2.0 * t + 2.0, 2.0)) + 1.0) / 2.0;
    case Easing::OutCirc:
        return std::sqrt(1.0 - std::pow(t - 1.0, 2.0));
    case Easing::InBack: {
        constexpr double c1 = 1.70158;
        constexpr double c3 = c1 + 1.0;
        return c3 * t * t * t - c1 * t * t;
    }
    case Easing::InOutBack: {
        constexpr double c1 = 1.70158;
        constexpr double c2 = c1 * 1.525;
        return t < 0.5
            ? (std::pow(2.0 * t, 2.0) * ((c2 + 1.0) * 2.0 * t - c2)) / 2.0
            : (std::pow(2.0 * t - 2.0, 2.0) * ((c2 + 1.0) * (2.0 * t - 2.0) + c2) + 2.0) / 2.0;
    }
    case Easing::OutBack: {
        constexpr double c1 = 1.70158;
        constexpr double c3 = c1 + 1.0;
        return 1.0 + c3 * std::pow(t - 1.0, 3.0) + c1 * std::pow(t - 1.0, 2.0);
    }
    case Easing::InElastic: {
        constexpr double c4 = (2.0 * kPi) / 3.0;
        if (t == 0.0) {
            return 0.0;
        }
        if (t == 1.0) {
            return 1.0;
        }
        return -(std::pow(2.0, 10.0 * t - 10.0)) * std::sin((t * 10.0 - 10.75) * c4);
    }
    case Easing::InOutElastic: {
        constexpr double c5 = (2.0 * kPi) * 4.5;
        if (t == 0.0) {
            return 0.0;
        }
        if (t == 0.5) {
            return 0.5;
        }
        if (t == 1.0) {
            return 1.0;
        }
        return t < 0.5
            ? -(std::pow(2.0, 20.0 * t - 10.0) * std::sin((20.0 * t - 11.125) * c5)) / 2.0
            : (std::pow(2.0, -20.0 * t + 10.0) * std::sin((20.0 * t - 11.125) * c5)) / 2.0
                  + 1.0;
    }
    case Easing::OutElastic: {
        constexpr double c4 = (2.0 * kPi) / 3.0;
        if (t == 0.0) {
            return 0.0;
        }
        if (t == 1.0) {
            return 1.0;
        }
        return std::pow(2.0, -10.0 * t) * std::sin((t * 10.0 - 0.75) * c4) + 1.0;
    }
    case Easing::InBounce:
        return in_bounce(t);
    case Easing::InOutBounce:
        return t < 0.5 ? in_bounce(2.0 * t) / 2.0
                       : out_bounce(2.0 * t - 1.0) / 2.0 + 0.5;
    case Easing::OutBounce:
        break;
    }
    // OutBounce is the final curve; an out-of-range ordinal cast degrades to it
    // deterministically rather than choosing between the valid curves.
    return out_bounce(t);
}

} // namespace

const char* to_string(Easing easing) {
    switch (easing) {
    case Easing::None:         return "none";
    case Easing::Round:        return "round";
    case Easing::Linear:        return "linear";
    case Easing::InSine:       return "in_sine";
    case Easing::InOutSine:     return "in_out_sine";
    case Easing::OutSine:       return "out_sine";
    case Easing::InQuad:        return "in_quad";
    case Easing::InOutQuad:     return "in_out_quad";
    case Easing::OutQuad:       return "out_quad";
    case Easing::InCubic:       return "in_cubic";
    case Easing::InOutCubic:     return "in_out_cubic";
    case Easing::OutCubic:      return "out_cubic";
    case Easing::InQuart:       return "in_quart";
    case Easing::InOutQuart:    return "in_out_quart";
    case Easing::OutQuart:      return "out_quart";
    case Easing::InQuint:       return "in_quint";
    case Easing::InOutQuint:    return "in_out_quint";
    case Easing::OutQuint:      return "out_quint";
    case Easing::InExpo:        return "in_expo";
    case Easing::InOutExpo:      return "in_out_expo";
    case Easing::OutExpo:        return "out_expo";
    case Easing::InCirc:        return "in_circ";
    case Easing::InOutCirc:      return "in_out_circ";
    case Easing::OutCirc:        return "out_circ";
    case Easing::InBack:         return "in_back";
    case Easing::InOutBack:      return "in_out_back";
    case Easing::OutBack:        return "out_back";
    case Easing::InElastic:     return "in_elastic";
    case Easing::InOutElastic:   return "in_out_elastic";
    case Easing::OutElastic:     return "out_elastic";
    case Easing::InBounce:      return "in_bounce";
    case Easing::InOutBounce:    return "in_out_bounce";
    case Easing::OutBounce:      return "out_bounce";
    }
    return "unknown";
}

bool easing_from_string(std::string_view text, Easing& out) {
    for (std::size_t i = 0; i < kEasingCount; ++i) {
        const auto candidate = static_cast<Easing>(i);
        if (text == to_string(candidate)) {
            out = candidate;
            return true;
        }
    }
    return false;
}

double apply_easing(Easing easing, double progress) {
    double t = progress;
    if (t < 0.0) {
        t = 0.0;
    } else if (t > 1.0) {
        t = 1.0;
    }
    return evaluate(easing, t);
}

} // namespace avui
