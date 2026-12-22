// Explicit observation inputs permit testing this same
// control with deterministic queue/timestamp traces in a separate P4 program.
control PttTelemetry(inout headers_t hdr, in bit<9> eport,
                     in bit<19> q, in bit<48> now) {
    register<bit<12>>(1) switch_id_reg;
    // The change-based sampler adds one optional per-port register.
    register<bit<32>>(512) prev_q_reg;
    register<bit<32>>(512) trend_q8_reg;
    register<bit<48>>(512) last_epoch_reg;
    register<bit<2>>(512) state_reg;
    register<bit<8>>(512) recovery_count_reg;
    register<bit<32>>(512) sample_counter_reg;
    register<bit<48>>(512) last_report_reg;
    register<bit<1>>(512) initialized_reg;

#ifdef CHANGE_QUIET
    // Zero denotes no successful record. Other values encode depth plus one.
    register<bit<20>>(512) report_code_reg;
#endif

    apply {
        if (hdr.ipv4.isValid() && hdr.udp.isValid()) {
            bit<32> port = (bit<32>)eport;
            bit<32> q32 = (bit<32>)q;
            bit<12> switch_id;
            bit<32> prev_q;
            bit<32> trend;
            bit<48> last_epoch;
            bit<2> state;
            bit<8> recovery;
            bit<32> sample_count;
            bit<48> last_report;
            bit<1> initialized;
#ifndef PER_DEPARTURE_DEPTH
            bit<32> near_q;
            bit<2> target;
            bit<4> near_shift = NEAR_SHIFT;
#endif
            bit<32> far_q;
            bit<48> elapsed;
            bool emit;
            bit<3> reason;
            bit<16> extra;
#ifdef CHANGE_QUIET
            bit<20> report_code;
            bit<20> current_code = (bit<20>)q + 1;
            bit<20> limit;
#endif
#ifdef PTT_QUEUE_TRACE
            bit<1> normal_epoch = 0;
            bit<1> inserted = 0;
            bit<8> ptt_bytes = 0;
#endif
            bit<48> epoch_us = EPOCH_US;
            bit<48> gap_reset_us = GAP_RESET_US;
            bit<4> far_shift = FAR_SHIFT;
#ifdef WATCH_DEPTH
            bit<32> watch_depth = WATCH_DEPTH;
#endif
#ifdef BURST_DEPTH
            bit<32> burst_depth = BURST_DEPTH;
#endif
            switch_id_reg.read(switch_id, 0);
#ifdef PORT_EPOCH_US
            if (switch_id == PORT_EPOCH_SWITCH && eport == PORT_EPOCH_PORT) {
                epoch_us = PORT_EPOCH_US;
                gap_reset_us = PORT_GAP_RESET_US;
#ifdef PORT_WATCH_DEPTH
                watch_depth = PORT_WATCH_DEPTH;
#endif
#ifdef PORT_BURST_DEPTH
                burst_depth = PORT_BURST_DEPTH;
#endif
#ifdef PORT_NEAR_SHIFT
#ifndef PER_DEPARTURE_DEPTH
                near_shift = PORT_NEAR_SHIFT;
#endif
                far_shift = PORT_FAR_SHIFT;
#endif
            }
#endif

            // Serialize the per-port read/modify/write transaction.
            @atomic {
                prev_q_reg.read(prev_q, port);
                trend_q8_reg.read(trend, port);
                last_epoch_reg.read(last_epoch, port);
                state_reg.read(state, port);
                recovery_count_reg.read(recovery, port);
                sample_counter_reg.read(sample_count, port);
                last_report_reg.read(last_report, port);
                initialized_reg.read(initialized, port);
                if (initialized == 0) {
                    prev_q = q32;
                    trend = 0;
                    recovery = 0;
                    state = STATE_QUIET;
                    sample_count = 0;
                    last_report = 0;
                    last_epoch = now;
                    initialized = 1;
                }
                // Modular subtraction also works across the 48-bit clock wrap.
                elapsed = now - last_epoch;
                if (elapsed >= epoch_us) {
                    if (elapsed >= IDLE_RESET_US && q32 < Q_RELEASE) {
                        trend = 0;
                        recovery = 0;
                        state = STATE_QUIET;
                        prev_q = q32;
                    } else if (elapsed > gap_reset_us) {
                        // retain state AND recovery.
                        trend = 0;
                        prev_q = q32;
                    } else {
                        bit<32> delta = 0;
#ifdef PTT_QUEUE_TRACE
                        normal_epoch = 1;
#endif
                        if (q32 > prev_q) { delta = q32 - prev_q; }
                        trend = trend - (trend >> EWMA_ALPHA_SHIFT)
                                      + (delta << EWMA_DELTA_SHIFT);
#ifndef PER_DEPARTURE_DEPTH
                        near_q = q32 + (trend >> near_shift);
                        far_q = q32 + (trend >> far_shift);
#ifdef BURST_DEPTH
                        if (q32 >= burst_depth) {
#else
                        if (q32 >= Q_EVENT || near_q >= Q_EVENT) {
#endif
                            target = STATE_BURST;
#ifdef WATCH_DEPTH
                        } else if (q32 >= watch_depth) {
#elif defined(FAST_WATCH)
                        } else if (far_q >= Q_EVENT ||
                                   (state == STATE_QUIET &&
                                    q32 + ((delta << 8) >> far_shift) >= Q_EVENT)) {
#else
                        } else if (far_q >= Q_EVENT) {
#endif
                            target = STATE_WATCH;
                        } else {
                            target = STATE_QUIET;
                        }
#ifdef IMMEDIATE_RECOVERY
                        state = target;
                        recovery = 0;
#else
                        if (target > state) {
                            state = target;
                            recovery = 0;
                        } else if (target < state) {
                            recovery = recovery + 1;
                            if (recovery >= RECOVERY_EPOCHS) {
                                state = state - 1;
                                recovery = 0;
                            }
                        } else {
                            recovery = 0;
                        }
#endif
#endif
                        prev_q = q32;
                    }
                    last_epoch = now;
                }
#ifdef PER_DEPARTURE_DEPTH
                // Apply the current depth on the first packet and between updates too.
                if (q32 >= burst_depth) {
                    state = STATE_BURST;
                } else if (q32 >= watch_depth) {
                    state = STATE_WATCH;
                } else {
                    state = STATE_QUIET;
                }
#endif
                // Current projection even between epochs or on reset.
                far_q = q32 + (trend >> far_shift);
#ifdef CHANGE_QUIET
                report_code_reg.read(report_code, port);
                limit = state == STATE_BURST ? (bit<20>)1 :
                        (state == STATE_WATCH ? (bit<20>)CHANGE_WATCH : (bit<20>)CHANGE_QUIET);
#ifdef CHANGE_WATCH_AT_RELEASE
                // Apply the WATCH limit between epochs without changing the reported state.
                if (state == STATE_QUIET && q32 >= Q_RELEASE) {
                    limit = CHANGE_WATCH;
                }
#endif
                if (report_code == 0) {
                    emit = true;
                    reason = REASON_INITIAL;
                } else if (current_code >= report_code) {
                    emit = current_code - report_code >= limit;
                    reason = REASON_RISE;
                } else {
#ifdef CHANGE_FALL
                    limit = CHANGE_FALL;
#elif defined(CHANGE_LOW_FALL)
                    // Use the state limit through high-depth reversals.
                    if (q32 < Q_RELEASE) {
                        limit = CHANGE_LOW_FALL;
                    }
#endif
                    emit = report_code - current_code >= limit;
                    reason = REASON_FALL;
                }
#else
                if (state == STATE_BURST) {
                    emit = true;
                    reason = q32 >= Q_EVENT ? (bit<3>)REASON_EMERGENCY_THRESHOLD
                                            : (bit<3>)REASON_PREDICTIVE_NEAR;
                } else if (state == STATE_WATCH) {
                    emit = (sample_count & (bit<32>)WATCH_MASK) == 0;
                    reason = REASON_PERIODIC_WATCH;
                } else {
                    emit = (sample_count & (bit<32>)QUIET_MASK) == 0;
                    reason = REASON_PERIODIC_QUIET;
                }
#endif
                // Select BEFORE incrementing.
                sample_count = sample_count + 1;
                elapsed = now - last_report;
                if (!emit && elapsed >= MAX_SILENCE_US) {
                    emit = true;
                    reason = REASON_FRESHNESS;
                }
                if (emit) {
                    if (hdr.ptt_shim.isValid() && hdr.ptt_shim.hop_count == MAX_HOPS) {
                        hdr.ptt_shim.flags = hdr.ptt_shim.flags | 1;
                        hdr.udp.checksum = 0;
                    } else {
                        extra = hdr.ptt_shim.isValid() ? (bit<16>)12 : (bit<16>)20;
                        // No partial insertion or 16-bit length wrap.
                        if (hdr.ipv4.totalLen <= (bit<16>)65535 - extra &&
                            hdr.udp.length <= (bit<16>)65535 - extra) {
                            if (!hdr.ptt_shim.isValid()) {
                                hdr.ptt_shim.setValid();
                                hdr.ptt_shim.magic = PTT_MAGIC;
                                hdr.ptt_shim.version = PTT_VERSION;
                                hdr.ptt_shim.flags = 0;
                                hdr.ptt_shim.hop_count = 0;
                                hdr.ptt_shim.original_udp_dport = hdr.udp.dstPort;
                                hdr.ptt_shim.reserved = 0;
                                hdr.udp.dstPort = INT_PORT;
                            }
                            hdr.hops.push_front(1);
                            // push_front invalidates the new slot.
                            hdr.hops[0].setValid();
                            hdr.hops[0].switch_id = switch_id;
                            hdr.hops[0].egress_port = eport;
                            hdr.hops[0].state = state;
                            hdr.hops[0].reason = reason;
                            hdr.hops[0].qdepth = q;
                            hdr.hops[0].q_pred_far = far_q > 0x7ffff
                                ? (bit<19>)0x7ffff : (bit<19>)far_q;
                            hdr.hops[0].timestamp_low = now[31:0];
                            hdr.ptt_shim.hop_count = hdr.ptt_shim.hop_count + 1;
                            hdr.ipv4.totalLen = hdr.ipv4.totalLen + extra;
                            hdr.udp.length = hdr.udp.length + extra;
                            hdr.udp.checksum = 0;
                            // Actual insertion only.
                            last_report = now;
#ifdef CHANGE_QUIET
                            report_code_reg.write(port, current_code);
#endif
#ifdef PTT_QUEUE_TRACE
                            inserted = 1;
#endif
                        }
                    }
                }
                prev_q_reg.write(port, prev_q);
                trend_q8_reg.write(port, trend);
                last_epoch_reg.write(port, last_epoch);
                state_reg.write(port, state);
                recovery_count_reg.write(port, recovery);
                sample_counter_reg.write(port, sample_count);
                last_report_reg.write(port, last_report);
                initialized_reg.write(port, initialized);
            }
#ifdef PTT_QUEUE_TRACE
            // One observation per eligible dequeue, including packets between epochs.
            if (hdr.ptt_shim.isValid()) {
                ptt_bytes = hdr.ptt_shim.hop_count * 12 + 8;
            }
            log_msg("PTT_QUEUE {},{},{},{},{},{},{},{},{},{},{},{}",
                    {switch_id, eport, sample_count, now, q, normal_epoch,
                     trend, state, (bit<1>)emit, inserted, hdr.ipv4.totalLen, ptt_bytes});
#endif
        }
    }
}
